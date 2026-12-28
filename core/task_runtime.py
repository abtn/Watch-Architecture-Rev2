"""Application-controlled Task admission, failure reporting, and finalization."""

import hashlib
import json
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Literal, Mapping
from uuid import UUID, uuid4, uuid5

from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from core.control_room import (
    create_assess_knowledge_lifecycle_task,
    create_assess_knowledge_quality_task,
    create_assess_knowledge_revalidation_task,
    create_evaluate_outcome_task,
)
from core.database_locking import (
    CanonicalLockCoordinator,
    LockAcquisitionError,
    RowLockMode,
    scalar_for_update,
    scalar_with_lock,
)
from core.learning_history import (
    KnowledgeHistoryError,
    decode_state_snapshot,
    encode_state_snapshot,
    knowledge_item_content_hash,
    knowledge_item_state,
    reconstruct_knowledge_item_history,
)
from core.models import (
    ConfidenceChange,
    Evaluation,
    Event,
    EvidenceLink,
    KnowledgeItem,
    KnowledgeLifecycleAssessment,
    KnowledgeQualityAssessment,
    KnowledgeRevalidationAssessment,
    LearningChange,
    LearningChangeOperatorProvenance,
    Objective,
    Outcome,
    Plan,
    PlanAction,
    Task,
    TaskGenerationCharge,
    Team,
    TeamPolicy,
)
from core.objectives import ObjectiveService, TaskNotFound
from core.operator_approval import (
    _STALE_OPERATOR_APPROVAL_REASONS,
    OperatorApprovalValidationError,
    is_supported_learning_change,
    parse_request_event_payload,
)
from core.policy import InvalidPolicyError, daily_task_quota
from core.snapshot_store import SnapshotStore
from core.state_assessment import _canonical_json, _timestamp

_TERMINAL_EVENTS = ("task_completed", "task_failed", "task_stopped")
_RETRY_EVENTS = ("task_attempt_failed", "task_retry_scheduled")
_TERMINAL_STATUSES = frozenset({"done", "failed", "stopped"})
_EVALUATION_SUCCESS_CATEGORIES = frozenset({
    "success_evaluation_recorded",
    "success_evaluation_rejected",
})
_STRATEGY_SUCCESS_CATEGORIES = frozenset(
    {"success_strategy_accepted", "success_strategy_rejected"}
)
_PLAN_SUCCESS_CATEGORIES = frozenset({"success_plan_created"})
_CONTROL_TASK_SUCCESS_CATEGORIES = (
    _STRATEGY_SUCCESS_CATEGORIES | _PLAN_SUCCESS_CATEGORIES
)
_LEARNING_CHANGE_SUCCESS_CATEGORIES = frozenset(
    {"success_learning_change_proposed"}
)
_LEARNING_CHANGE_DECISION_SUCCESS_CATEGORIES = frozenset(
    {
        "success_learning_change_accepted",
        "success_learning_change_rejected",
    }
)
_KNOWLEDGE_REVIEW_SUCCESS_CATEGORIES = frozenset({"success_knowledge_reviewed"})
_KNOWLEDGE_QUALITY_SUCCESS_CATEGORIES = frozenset(
    {"success_knowledge_quality_assessed"}
)
_KNOWLEDGE_QUALITY_TASK_TYPE = "assess_knowledge_quality"
_KNOWLEDGE_REVALIDATION_SUCCESS_CATEGORIES = frozenset(
    {"success_knowledge_revalidation_assessed"}
)
_KNOWLEDGE_REVALIDATION_TASK_TYPE = "assess_knowledge_revalidation"
_KNOWLEDGE_REVALIDATION_REQUEST_EVENT_TYPE = (
    "knowledge_revalidation_assessment_task_requested"
)
_KNOWLEDGE_REVALIDATION_ALLOWED_WRITES = ["KnowledgeRevalidationAssessment"]
_KNOWLEDGE_REVALIDATION_MAX_ATTEMPTS = 3
_KNOWLEDGE_REVALIDATION_BUDGET = {
    "max_tool_calls": 0,
    "max_cost_usd": 0.0,
    "deadline_seconds": 30,
}
_KNOWLEDGE_LIFECYCLE_SUCCESS_CATEGORIES = frozenset(
    {"success_knowledge_lifecycle_assessed"}
)
_KNOWLEDGE_LIFECYCLE_TASK_TYPE = "assess_knowledge_lifecycle"
_KNOWLEDGE_LIFECYCLE_REQUEST_EVENT_TYPE = (
    "knowledge_lifecycle_assessment_task_requested"
)
_KNOWLEDGE_LIFECYCLE_ALLOWED_WRITES = ["KnowledgeLifecycleAssessment"]
_KNOWLEDGE_LIFECYCLE_MAX_ATTEMPTS = 3
_KNOWLEDGE_LIFECYCLE_BUDGET = {
    "max_tool_calls": 0,
    "max_cost_usd": 0.0,
    "deadline_seconds": 30,
}
_KNOWLEDGE_QUALITY_REQUEST_EVENT_TYPE = "knowledge_quality_assessment_task_requested"
_KNOWLEDGE_QUALITY_RECORDED_EVENT_TYPE = "knowledge_quality_assessment_recorded"
_KNOWLEDGE_QUALITY_ALLOWED_WRITES = ["KnowledgeQualityAssessment"]
_KNOWLEDGE_QUALITY_MAX_ATTEMPTS = 3
_KNOWLEDGE_QUALITY_BUDGET = {
    "max_tool_calls": 0,
    "max_cost_usd": 0.0,
    "deadline_seconds": 30,
}
_OPERATOR_DECISION_EVENT_TYPES = (
    "learning_change_accepted",
    "learning_change_rejected",
)
_SUCCESS_CATEGORIES = (
    frozenset({"success_signal_created", "success_no_change"})
    | _EVALUATION_SUCCESS_CATEGORIES
    | _LEARNING_CHANGE_SUCCESS_CATEGORIES
    | _LEARNING_CHANGE_DECISION_SUCCESS_CATEGORIES
    | _KNOWLEDGE_REVIEW_SUCCESS_CATEGORIES
    | _KNOWLEDGE_QUALITY_SUCCESS_CATEGORIES
    | _KNOWLEDGE_REVALIDATION_SUCCESS_CATEGORIES
    | _KNOWLEDGE_LIFECYCLE_SUCCESS_CATEGORIES
    | frozenset({"success_operator_update_committed"})
    | frozenset({"success_team_activated"})
    | frozenset({"success_update_thread_committed"})
    | frozenset({"success_signal_triaged"})
    | _CONTROL_TASK_SUCCESS_CATEGORIES
    | frozenset({"success_decay_applied"})
)
_RESULT_CATEGORIES = _SUCCESS_CATEGORIES | {"terminal_failure", "terminal_stopped"}

# ADR-0030 §2: a `running` Task whose latest `task_started` Event is older than
# this is interrupted. The comparison is strict, so a start exactly at the
# boundary is not yet stale.
_INTERRUPTION_AGE = timedelta(seconds=60)
_INTERRUPTION_REASON = "interrupted_execution"

# Recovery resolves per-Task races into its result instead of aborting the whole
# scan, so one Task another caller already advanced cannot block dispatcher
# startup. These are the finalization reasons that describe a lost race rather
# than recorded-state corruption; corruption and conflicts propagate unchanged.
_SKIPPED_FINALIZATION_REASONS = frozenset({"stale_attempt", "task_not_running"})

_OPERATOR_TASK_TYPE = "approve_learning_change"
_OPERATOR_UPDATE_TASK_TYPE = "operator_update"
_OPERATOR_TASK_TYPES = frozenset(
    {_OPERATOR_TASK_TYPE, _OPERATOR_UPDATE_TASK_TYPE, "activate_team"}
)
_OBJECTIVE_LIFECYCLE_TASK_TYPES = frozenset(
    {"transition_objective", "transition_plan"}
)
_OPERATOR_REQUEST_EVENT_TYPE = "operator_task_requested"
_OPERATOR_ALLOWED_WRITES = ["LearningChange", "KnowledgeItem"]
_OPERATOR_MAX_ATTEMPTS = 3
_EVALUATION_TASK_TYPE = "evaluate_outcome"
_EVALUATION_REQUEST_EVENT_TYPE = "evaluation_task_requested"
_EVALUATION_ALLOWED_WRITES = ["Evaluation", "EvidenceLink"]
_EVALUATION_MAX_ATTEMPTS = 3
_EVALUATION_DEADLINE_SECONDS = 30
_R6G_EVALUATOR_KIND = "rule"
_R6G_EVALUATOR_IDENTITY = "watch.r6g.ingest-source-rules"
_R6G_EVALUATOR_REVISION = "1"
_R6G_EVALUATION_NAMESPACE = UUID("b10ac39a-2c9c-5ad1-9d2e-4f6ec9bfa1de")
_R6G_EVALUATION_BUDGET = {
    "max_tool_calls": 0,
    "max_cost_usd": 0,
    "deadline_seconds": _EVALUATION_DEADLINE_SECONDS,
}
_R6G_SOURCE_RESULTS = frozenset(
    {"success_signal_created", "success_no_change", "terminal_failure"}
)


@dataclass(frozen=True)
class AdmissionResult:
    task_id: UUID
    attempt_count: int
    event_id: UUID
    admitted_at: datetime
    admitted_monotonic: float
    replayed: bool = False


@dataclass(frozen=True)
class SignalEvidence:
    """One Signal's contribution to a terminal observation."""

    signal_id: UUID
    snapshot_ref: str
    content_hash: str


@dataclass(frozen=True)
class SignalTriageObservation:
    """Immutable D5.2 triage result attached to a terminal Task observation."""

    signal_id: UUID
    disposition: Literal["matched", "duplicate", "deferred"]
    schema_version: Literal[1] = 1
    thread_id: UUID | None = None
    duplicate_of_signal_id: UUID | None = None
    reason_code: str | None = None
    explanation: str = ""


@dataclass(frozen=True)
class ThreadResolutionObservation:
    operation: Literal["resolve_thread"]
    thread_id: UUID
    from_status: Literal["active", "dormant"]
    to_status: Literal["resolved"]
    reason: str
    resolved_event_id: UUID


@dataclass(frozen=True)
class DecayExecutionObservation:
    manifest_snapshot_ref: str
    manifest_content_hash: str
    envelope_integrity_hash: str
    plan_hash: str
    as_of: str
    semantic_request_fingerprint: str
    clock_rebase_generation: int


@dataclass(frozen=True)
class TerminalObservation:
    """A deterministic terminal observation for a `task_execution` Outcome."""

    task_id: UUID
    attempt: int
    result_category: Literal[
        "success_signal_created", "success_no_change", "success_signal_triaged",
        "success_evaluation_recorded",
        "success_evaluation_rejected", "success_learning_change_proposed",
        "success_learning_change_accepted", "success_learning_change_rejected",
        "success_knowledge_reviewed",
        "success_knowledge_quality_assessed",
        "success_knowledge_revalidation_assessed",
        "success_knowledge_lifecycle_assessed",
        "success_operator_update_committed",
        "success_update_thread_committed", "success_team_activated",
        "success_strategy_accepted",
        "success_strategy_rejected", "success_plan_created",
        "success_decay_applied", "terminal_failure", "terminal_stopped"
    ]
    observed_at: datetime
    signals: tuple[SignalEvidence, ...] = ()
    failure_reason: str | None = None
    evaluation_id: UUID | None = None
    learning_change_id: UUID | None = None
    strategy_event_id: UUID | None = None
    plan_id: UUID | None = None
    plan_event_id: UUID | None = None
    knowledge_quality_assessment_id: UUID | None = None
    knowledge_revalidation_assessment_id: UUID | None = None
    knowledge_lifecycle_assessment_id: UUID | None = None
    resolution: ThreadResolutionObservation | None = None
    signal_triage: SignalTriageObservation | None = None
    decay_execution: DecayExecutionObservation | None = None
    stopped_reason: str | None = None


@dataclass(frozen=True)
class FinalizationResult:
    task_id: UUID
    status: str
    attempt_count: int
    event_ids: tuple[UUID, ...]
    outcome_id: UUID
    replayed: bool = False


@dataclass(frozen=True)
class FailureObservation:
    """One worker-reported attempt failure.

    `retryable` is the caller's transport-level classification; `TaskRuntime`
    decides only whether the retry limit permits another start. `reason` is
    recorded verbatim, because accepted documents require a categorized reason
    but prescribe no closed failure-reason vocabulary.
    """

    task_id: UUID
    attempt: int
    observed_at: datetime
    reason: str
    retryable: bool


@dataclass(frozen=True)
class FailureResult:
    """The outcome of one failure report.

    `retry_scheduled` separates a retry transition from a terminal
    finalization. `terminal` is populated only when an Outcome was created.
    """

    task_id: UUID
    retry_scheduled: bool
    status: str
    attempt_count: int
    event_ids: tuple[UUID, ...]
    terminal: FinalizationResult | None = None


class TaskNotEligible(ValueError):
    pass


class TaskNotFinalizable(ValueError):
    """Raised when a failure report or finalization request is invalid."""


class TriageAssessmentStaleError(TaskNotFinalizable):
    """The committed assessment no longer describes current matcher inputs."""

    def __init__(self) -> None:
        super().__init__("assessment_receipt_stale")


@dataclass(frozen=True)
class InterruptedTask:
    """One `running` Task and the latest start of its current attempt.

    `started_at` is `None` when the current attempt has no `task_started`
    Event. That is inconsistent recorded state, not a stale start, so it is
    reported rather than assigned a fabricated time.
    """

    task_id: UUID
    attempt: int
    started_at: datetime | None


@dataclass(frozen=True)
class RecoveryResult:
    """What one `recover_interrupted()` call actually changed.

    `retried`, `failed`, and `completed` name Tasks this call transitioned;
    `skipped` names candidates another operation had already advanced past.
    `inconsistent` names `running` Tasks whose current attempt has no usable
    `task_started` Event; they are reported, never mutated. A completed Operator
    Task means recovery found its already committed LearningChange decision and
    finalized it through the ordinary TaskRuntime path.
    """

    retried: tuple[UUID, ...] = ()
    failed: tuple[UUID, ...] = ()
    skipped: tuple[UUID, ...] = ()
    inconsistent: tuple[UUID, ...] = ()
    completed: tuple[UUID, ...] = ()


def _canonical_retirement_operator_id(
    session: Session, learning_change: LearningChange
) -> str:
    provenance = session.get(
        LearningChangeOperatorProvenance, learning_change.id
    )
    if provenance is None:
        raise KnowledgeHistoryError("retirement_operator_provenance_missing")
    from core.operator_approval import canonical_operator_identity

    return canonical_operator_identity(provenance.issuer, provenance.subject)


def _default_triage_explanation(payload: Mapping[str, Any]) -> str:
    selected = payload.get("selected_result")
    if not isinstance(selected, Mapping):
        raise TaskNotFinalizable("triage_assessment_selection_invalid")
    disposition = selected.get("disposition")
    if disposition == "matched":
        return "Matched an eligible active Thread."
    if disposition == "duplicate":
        return "Duplicate of the canonical Team Signal."
    reason = selected.get("reason_code")
    if isinstance(reason, str) and reason:
        return f"Triage deferred: {reason}."
    raise TaskNotFinalizable("triage_assessment_selection_invalid")


class TaskRuntime:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        snapshot_store: SnapshotStore | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._snapshot_store = snapshot_store

    def complete_knowledge_review(self, task_id: UUID) -> FinalizationResult:
        """Run or replay one already-created review Task through this runtime.

        The host/scheduler only enqueues the ordinary Task. This method adds no
        scheduler or dispatch loop: it composes the existing admission and
        terminal-finalization transitions. A completed Task is replayed from
        its durable terminal Outcome rather than being admitted a second time.
        """
        with self._session_factory() as session:
            task = session.get(Task, task_id)
            if task is None:
                raise TaskNotFound(f"Task {task_id} does not exist")
            if task.task_type != "review_knowledge":
                raise TaskNotEligible("unsupported_task_type")

            if task.status == "done":
                outcome = session.scalar(
                    select(Outcome).where(
                        Outcome.recorded_by_task_id == task.id,
                        Outcome.outcome_type == "task_execution",
                    )
                )
                completed_event = session.scalar(
                    select(Event).where(
                        Event.task_id == task.id,
                        Event.type == "task_completed",
                    )
                )
                if (
                    outcome is None
                    or outcome.observed_at is None
                    or completed_event is None
                    or completed_event.payload.get("result_category")
                    != "success_knowledge_reviewed"
                    or completed_event.payload.get("outcome_id") != str(outcome.id)
                ):
                    raise TaskNotEligible("review_task_not_successfully_completed")
                attempt = task.attempt_count
                observed_at = outcome.observed_at
            elif task.status == "pending":
                attempt = None
                observed_at = None
            else:
                raise TaskNotEligible("review_task_not_pending")

        if attempt is None:
            admission = self.admit(task_id)
            attempt = admission.attempt_count
            observed_at = datetime.now(timezone.utc)

        if attempt is None or observed_at is None:
            raise TaskNotFinalizable("knowledge_review_observation_missing")
        return self.finalize(
            TerminalObservation(
                task_id=task_id,
                attempt=attempt,
                result_category="success_knowledge_reviewed",
                observed_at=observed_at,
            )
        )

    def execute_triage_signal(
        self,
        task_id: UUID,
        *,
        expected_embedding_space_key: str | None = None,
        explanation_builder: Callable[[Mapping[str, Any]], str] | None = None,
    ) -> FinalizationResult:
        """Run Transaction 1 once, then finalize or replay its durable receipt."""
        from core.triage_receipt import (
            TriageIncomingProjectionUnavailable,
            TriageReceiptError,
            _validate_task,
            record_triage_assessment_receipt,
        )

        with self._session_factory() as session:
            task = session.get(Task, task_id)
            if task is None:
                raise TaskNotFound(f"Task {task_id} does not exist")
            if task.task_type != "triage_signal":
                raise TaskNotEligible("unsupported_task_type")
            if task.status == "done":
                prior = self._prior_terminal(session, task.id)
                if (
                    prior is None
                    or prior.observation_snapshot_ref is None
                    or prior.observed_at is None
                    or self._snapshot_store is None
                ):
                    raise TaskNotFinalizable("recorded_triage_outcome_corrupt")
                try:
                    snapshot = json.loads(
                        self._snapshot_store.read(
                            prior.observation_snapshot_ref
                        ).decode("utf-8")
                    )
                    nested = snapshot["signal_triage"]
                    triage = SignalTriageObservation(
                        schema_version=nested["schema_version"],
                        signal_id=UUID(nested["signal_id"]),
                        disposition=nested["disposition"],
                        thread_id=(
                            UUID(nested["thread_id"])
                            if nested["thread_id"] is not None
                            else None
                        ),
                        duplicate_of_signal_id=(
                            UUID(nested["duplicate_of_signal_id"])
                            if nested["duplicate_of_signal_id"] is not None
                            else None
                        ),
                        reason_code=nested["reason_code"],
                        explanation=nested["explanation"],
                    )
                    replay_observation = TerminalObservation(
                        task_id=task.id,
                        attempt=task.attempt_count,
                        result_category="success_signal_triaged",
                        observed_at=prior.observed_at,
                        signal_triage=triage,
                    )
                except (KeyError, TypeError, ValueError, UnicodeDecodeError) as error:
                    raise TaskNotFinalizable(
                        "recorded_triage_observation_corrupt"
                    ) from error
            else:
                if task.status != "running":
                    raise TaskNotEligible("triage_task_not_running")
                if (
                    type(task.attempt_count) is not int
                    or task.attempt_count < 1
                ):
                    raise TaskNotFinalizable("triage_task_attempt_invalid")
                _validate_task(task, task.id, task.attempt_count)
                replay_observation = None
                attempt = task.attempt_count

        if replay_observation is not None:
            return self.finalize(replay_observation)

        try:
            assessment = record_triage_assessment_receipt(
                self._session_factory,
                task_id=task_id,
                attempt=attempt,
                expected_embedding_space_key=expected_embedding_space_key,
            )
        except TriageIncomingProjectionUnavailable as error:
            failure = self.report_failure(
                FailureObservation(
                    task_id=task_id,
                    attempt=attempt,
                    observed_at=datetime.now(timezone.utc),
                    reason=error.reason,
                    retryable=False,
                )
            )
            if failure.terminal is None:
                raise TaskNotFinalizable("triage_failure_finalization_missing")
            return failure.terminal
        except TriageReceiptError as error:
            failure = self.report_failure(
                FailureObservation(
                    task_id=task_id,
                    attempt=attempt,
                    observed_at=datetime.now(timezone.utc),
                    reason=error.reason,
                    retryable=False,
                )
            )
            if failure.terminal is None:
                raise TaskNotFinalizable("triage_failure_finalization_missing")
            return failure.terminal

        if assessment.outcome == "pins_superseded":
            failure = self.report_failure(
                FailureObservation(
                    task_id=task_id,
                    attempt=attempt,
                    observed_at=datetime.now(timezone.utc),
                    reason="matching_pins_superseded",
                    retryable=False,
                )
            )
            if failure.terminal is None:
                raise TaskNotFinalizable("triage_failure_finalization_missing")
            return failure.terminal
        if assessment.payload is None:
            raise TaskNotFinalizable("triage_assessment_payload_missing")

        selected = assessment.payload["selected_result"]
        builder = explanation_builder or _default_triage_explanation
        explanation = builder(assessment.payload)
        observation = TerminalObservation(
            task_id=task_id,
            attempt=attempt,
            result_category="success_signal_triaged",
            observed_at=datetime.now(timezone.utc),
            signal_triage=SignalTriageObservation(
                schema_version=1,
                signal_id=UUID(assessment.payload["signal_id"]),
                disposition=selected["disposition"],
                thread_id=(
                    UUID(selected["thread_id"])
                    if selected["thread_id"] is not None
                    else None
                ),
                duplicate_of_signal_id=(
                    UUID(selected["duplicate_of_signal_id"])
                    if selected["duplicate_of_signal_id"] is not None
                    else None
                ),
                reason_code=selected["reason_code"],
                explanation=explanation,
            ),
        )
        try:
            return self.finalize(observation)
        except TriageAssessmentStaleError:
            failure = self.report_failure(
                FailureObservation(
                    task_id=task_id,
                    attempt=attempt,
                    observed_at=datetime.now(timezone.utc),
                    reason="assessment_receipt_stale",
                    retryable=False,
                )
            )
            if failure.terminal is None:
                raise TaskNotFinalizable("triage_stale_failure_finalization_missing")
            return failure.terminal
        except TriageReceiptError as error:
            failure = self.report_failure(
                FailureObservation(
                    task_id=task_id,
                    attempt=attempt,
                    observed_at=datetime.now(timezone.utc),
                    reason=error.reason,
                    retryable=False,
                )
            )
            if failure.terminal is None:
                raise TaskNotFinalizable("triage_failure_finalization_missing")
            return failure.terminal

    def admit(self, task_id: UUID) -> AdmissionResult:
        with self._session_factory.begin() as session:
            task_type = session.scalar(select(Task.task_type).where(Task.id == task_id))
            if task_type is None:
                raise TaskNotFound(f"Task {task_id} does not exist")
            task: Task | None
            if task_type in {"triage_signal", "apply_decay"}:
                task = CanonicalLockCoordinator(session).lock_task(task_id)
            else:
                task = ObjectiveService._lock_task(session, task_id)
            if task is None:
                raise TaskNotFound(f"Task {task_id} does not exist")

            if task.status != "pending":
                raise TaskNotEligible("task_not_pending")

            # A Task returned to `pending` by a retry must not be started again
            # once the pinned start limit is reached. Checked before the quota
            # window and before any start side effect, so a rejected exhausted
            # admission consumes nothing (ADR-0030 §1).
            if task.attempt_count >= task.max_attempts:
                raise TaskNotEligible("task_attempts_exhausted")

            operator_team: Team | None = None
            if task.task_type == "triage_signal":
                operator_team = self._validate_triage_task_admission(
                    session, task
                )
            elif task.task_type == "apply_decay":
                operator_team = self._validate_decay_task_admission(
                    session, task, snapshot_store=self._snapshot_store
                )
            elif task.task_type == _OPERATOR_TASK_TYPE:
                operator_team = self._validate_operator_admission(
                    session,
                    task,
                    snapshot_store=self._snapshot_store,
                    session_factory=self._session_factory,
                )
            elif task.task_type == _OPERATOR_UPDATE_TASK_TYPE:
                self._validate_operator_update_task_request(session, task)
            elif task.task_type == "activate_team":
                from core.team_activation import (
                    ActivateTeamError,
                    validate_activate_team_task_request,
                )

                try:
                    validate_activate_team_task_request(session, task)
                except ActivateTeamError as error:
                    raise TaskNotEligible(error.reason) from error
            elif task.task_type == "update_thread":
                from core.update_thread import (
                    UpdateThreadTaskError,
                    validate_update_thread_task_request,
                )

                try:
                    validate_update_thread_task_request(session, task)
                except UpdateThreadTaskError as error:
                    raise TaskNotEligible(error.reason) from error
            elif self._is_r6g_evaluation_task(session, task):
                try:
                    self._validate_evaluation_task_request(session, task)
                except TaskNotFinalizable as error:
                    raise TaskNotEligible(str(error)) from error
            elif self._is_knowledge_revalidation_task(session, task):
                if self._snapshot_store is None:
                    raise TaskNotEligible(
                        "knowledge_revalidation_snapshot_store_required"
                    )
                try:
                    self._validate_knowledge_revalidation_task_request(
                        session,
                        task,
                        require_proposed=True,
                        require_current=True,
                    )
                except TaskNotFinalizable as error:
                    raise TaskNotEligible(str(error)) from error
            elif self._is_knowledge_lifecycle_task(session, task):
                if self._snapshot_store is None:
                    raise TaskNotEligible(
                        "knowledge_lifecycle_snapshot_store_required"
                    )
                try:
                    self._validate_knowledge_lifecycle_task_request(
                        session,
                        task,
                        require_proposed=True,
                    )
                except TaskNotFinalizable as error:
                    raise TaskNotEligible(str(error)) from error
            elif self._is_knowledge_quality_task(session, task):
                try:
                    quality_request = self._validate_knowledge_quality_task_request(
                        session, task, require_proposed=False
                    )
                except TaskNotFinalizable as error:
                    raise TaskNotEligible(str(error)) from error
                learning_change = session.scalar(
                    select(LearningChange)
                    .where(
                        LearningChange.id == UUID(
                            quality_request["learning_change_id"]
                        ),
                        LearningChange.team_id == task.team_id,
                    )
                    .with_for_update(read=True)
                )
                if learning_change is None:
                    raise TaskNotEligible(
                        "knowledge_quality_learning_change_missing"
                    )
                if learning_change.status == "proposed":
                    if self._snapshot_store is None:
                        raise TaskNotEligible(
                            "knowledge_quality_snapshot_store_required"
                        )
                    from core.experience_distiller import (
                        ExperienceDistiller,
                        ExperienceDistillerError,
                    )
                    from core.knowledge_quality import (
                        KnowledgeQualityAssessmentError,
                        build_case_lineage_report,
                        sha256_json,
                    )

                    try:
                        _, canonical_pack = ExperienceDistiller(
                            self._session_factory,
                            self._snapshot_store,
                            provider=None,
                        ).validate_learning_change(session, learning_change)
                        canonical_lineage = build_case_lineage_report(
                            session,
                            task.team_id,
                            canonical_pack.evidence_basis,
                        )
                    except (
                        ExperienceDistillerError,
                        KnowledgeQualityAssessmentError,
                    ) as error:
                        raise TaskNotEligible(str(error)) from error
                    if (
                        canonical_pack.basis_hash
                        != quality_request["evidence_basis_hash"]
                        or sha256_json(canonical_lineage)
                        != quality_request["lineage_report_hash"]
                    ):
                        raise TaskNotEligible(
                            "knowledge_quality_canonical_evidence_stale"
                        )
                elif learning_change.status != "rejected":
                    raise TaskNotEligible(
                        "knowledge_quality_learning_change_already_decided"
                    )

            self._require_prerequisites(session, task)

            # Serialize admissions for this Team. A shared/read lock would
            # allow concurrent admissions to count the same remaining quota.
            team = operator_team or scalar_with_lock(
                session,
                select(Team).where(Team.id == task.team_id),
                model=Team,
                lock_mode=RowLockMode.NO_KEY_UPDATE,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_team_mode(:id, :lock_mode)"
                ),
                params={
                    "id": task.team_id,
                    "lock_mode": RowLockMode.NO_KEY_UPDATE.value,
                },
            )
            if team is None:
                raise TaskNotEligible("team_not_found")

            if task.task_type == "activate_team" and team.status != "configuring":
                raise TaskNotEligible("team_not_configuring")

            if team.status != "active" and task.task_type not in {
                "create_team",
                "configure_team",
                "activate_team",
            }:
                raise TaskNotEligible("team_not_active")

            policy = scalar_for_update(
                session,
                select(TeamPolicy).where(
                    TeamPolicy.team_id == task.team_id,
                    TeamPolicy.version == task.policy_version,
                ),
                model=TeamPolicy,
                read=True,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_team_policy("
                    ":team_id, :version, false)"
                ),
                params={"team_id": task.team_id, "version": task.policy_version},
                runtime_lock_sql=(
                    "SELECT * FROM watch_runtime_locks.lock_team_policy("
                    ":team_id, :version, false)"
                ),
            )
            if policy is None:
                raise TaskNotEligible("team_policy_missing")

            if task.objective_id is not None:
                objective = session.scalar(
                    select(Objective)
                    .where(Objective.id == task.objective_id)
                    .with_for_update(read=True)
                    .execution_options(populate_existing=True)
                )
                if objective is None:
                    raise TaskNotEligible("objective_not_found")
                if objective.team_id != task.team_id:
                    raise TaskNotEligible("objective_team_mismatch")
                if (
                    task.task_type not in _OBJECTIVE_LIFECYCLE_TASK_TYPES
                    and objective.status != "active"
                ):
                    raise TaskNotEligible("objective_not_active")

            if task.plan_id is not None:
                plan = session.scalar(
                    select(Plan)
                    .where(Plan.id == task.plan_id)
                    .with_for_update(read=True)
                    .execution_options(populate_existing=True)
                )
                if plan is None:
                    raise TaskNotEligible("plan_not_found")
                if plan.team_id != task.team_id:
                    raise TaskNotEligible("plan_team_mismatch")
                if (
                    task.objective_id is not None
                    and plan.objective_id != task.objective_id
                ):
                    raise TaskNotEligible("plan_objective_mismatch")
                if plan.status != "active":
                    raise TaskNotEligible("plan_not_active")

            if not isinstance(task.budget, dict):
                raise TaskNotEligible("invalid_task_budget")

            for field, kind, lower_bound in (
                ("max_tool_calls", int, 0),
                ("max_cost_usd", (int, float), 0),
            ):
                value = task.budget.get(field)
                if (
                    isinstance(value, bool)
                    or not isinstance(value, kind)
                    or value < lower_bound
                ):
                    raise TaskNotEligible("invalid_task_budget")

            if task.task_type not in _OPERATOR_TASK_TYPES:
                deadline_seconds = task.budget.get("deadline_seconds")
                if (
                    isinstance(deadline_seconds, bool)
                    or not isinstance(deadline_seconds, int)
                    or deadline_seconds < 1
                ):
                    raise TaskNotEligible("invalid_task_budget")

            # A missing daily quota preserves the existing unlimited behavior.
            # If the quota is explicitly configured, validate it strictly.
            # The same parser is used by the Plan boundary so that both
            # agree on which quota configurations are valid.
            try:
                daily_limit = daily_task_quota(policy.rules)
            except InvalidPolicyError as error:
                raise TaskNotEligible(str(error)) from error

            # Pair the durable UTC anchor with its process-local monotonic
            # equivalent before the quota query. Recovery reads task_started;
            # the live worker uses the paired monotonic value.
            admission_time = datetime.now(timezone.utc)
            admitted_monotonic = time.monotonic()

            if daily_limit is not None:
                day_start = admission_time.replace(
                    hour=0,
                    minute=0,
                    second=0,
                    microsecond=0,
                )
                next_day_start = day_start + timedelta(days=1)

                started_count = session.scalar(
                    select(func.count(Event.id))
                    .join(Task, Task.id == Event.task_id)
                    .where(
                        Task.team_id == task.team_id,
                        Event.type == "task_started",
                        Event.created_at >= day_start,
                        Event.created_at < next_day_start,
                    )
                ) or 0

                if started_count >= daily_limit:
                    raise TaskNotEligible(
                        "team_daily_task_quota_exhausted"
                    )

            # All changes below belong to the same transaction as the quota
            # check. If admission fails or commit raises, they roll back.
            task.status = "running"
            task.attempt_count += 1

            event = ObjectiveService._add_event(
                session,
                task.id,
                "task_started",
                {
                    "from_status": "pending",
                    "to_status": "running",
                    "attempt_count": task.attempt_count,
                },
            )

            event.created_at = admission_time

            session.flush()

            return AdmissionResult(
                task.id,
                task.attempt_count,
                event.id,
                admission_time,
                admitted_monotonic,
            )

    @staticmethod
    def _validate_decay_task_admission(
        session: Session,
        task: Task,
        *,
        snapshot_store: SnapshotStore | None,
    ) -> Team:
        """Validate the immutable decay request before consuming a Task start."""
        if snapshot_store is None:
            raise TaskNotEligible("decay_snapshot_store_required")
        from core.control_room import (
            _validate_decay_task_envelope,
            _validate_decay_task_replay,
        )
        from core.decay_identity import (
            ManualDecayTaskRequest,
            ScheduleSlotDecayTaskRequest,
            parse_request_event_payload,
        )
        from core.policy import decay_policy

        try:
            _validate_decay_task_envelope(
                task, task_id=task.id, team_id=task.team_id
            )
            coordinator = CanonicalLockCoordinator(session)
            team = coordinator.lock_team(task.team_id)
            if team.status != "active":
                raise TaskNotEligible("decay_team_not_active")
            events = list(
                session.scalars(
                    select(Event).where(
                        Event.task_id == task.id,
                        Event.type == "apply_decay_requested",
                    )
                )
            )
            if len(events) != 1 or not isinstance(events[0].payload, dict):
                raise TaskNotEligible("decay_request_event_invalid")
            payload = parse_request_event_payload(events[0].payload)
            request: ScheduleSlotDecayTaskRequest | ManualDecayTaskRequest
            if payload.identity_kind == "schedule_slot":
                request = ScheduleSlotDecayTaskRequest(
                    team_id=payload.team_id,
                    schedule_slot=payload.identity_key,
                    algorithm_version=payload.algorithm_version,
                    limit_profile_version=payload.limit_profile_version,
                )
            else:
                request = ManualDecayTaskRequest(
                    team_id=payload.team_id,
                    idempotency_token=payload.identity_key,
                    algorithm_version=payload.algorithm_version,
                    limit_profile_version=payload.limit_profile_version,
                )
            result = _validate_decay_task_replay(
                session,
                task=task,
                team=team,
                request=request,
                snapshot_store=snapshot_store,
            )
            envelope = result.envelope
            if envelope is None or envelope.task_id != task.id:
                raise TaskNotEligible("decay_manifest_invalid")
            policy = scalar_for_update(
                session,
                select(TeamPolicy).where(
                    TeamPolicy.team_id == task.team_id,
                    TeamPolicy.version == task.policy_version,
                ),
                model=TeamPolicy,
                read=True,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_team_policy("
                    ":team_id, :version, false)"
                ),
                params={"team_id": task.team_id, "version": task.policy_version},
                runtime_lock_sql=(
                    "SELECT * FROM watch_runtime_locks.lock_team_policy("
                    ":team_id, :version, false)"
                ),
            )
            if policy is None:
                raise TaskNotEligible("decay_pinned_policy_missing")
            parsed_policy = decay_policy(policy.rules)
            if (
                envelope.policy_version != task.policy_version
                or parsed_policy.decay_action != envelope.decay_action
                or parsed_policy.decay_window.total_seconds()
                != float(envelope.decay_window_seconds)
            ):
                raise TaskNotEligible("decay_pinned_policy_mismatch")
            return team
        except TaskNotEligible:
            raise
        except Exception as error:
            raise TaskNotEligible("decay_task_admission_invalid") from error

    @staticmethod
    def _validate_triage_task_admission(session: Session, task: Task) -> Team:
        """Validate the immutable D2 triage request before starting an attempt."""
        from core.triage_creation import TRIAGE_TASK_TYPE
        from core.triage_identity import (
            TRIAGE_IDENTITY_VERSION,
            canonical_triage_task_id,
        )
        from core.triage_receipt import (
            TriageReceiptError,
            _require_intake_witness,
            _validate_request_event,
            _validate_team_policy,
        )

        budget = task.budget
        if (
            task.task_type != TRIAGE_TASK_TYPE
            or task.signal_id is None
            or task.identity_version != TRIAGE_IDENTITY_VERSION
            or canonical_triage_task_id(task.team_id, task.signal_id) != task.id
            or task.allowed_writes != []
            or task.max_attempts != 3
            or type(task.max_attempts) is not int
            or task.objective_id is not None
            or task.plan_id is not None
            or task.plan_action_id is not None
            or task.completed_at is not None
            or not isinstance(budget, dict)
            or set(budget)
            != {"max_tool_calls", "max_cost_usd", "deadline_seconds"}
            or type(budget.get("max_tool_calls")) is not int
            or budget.get("max_tool_calls") != 0
            or type(budget.get("max_cost_usd")) is not float
            or budget.get("max_cost_usd") != 0.0
            or type(budget.get("deadline_seconds")) is not int
            or budget.get("deadline_seconds") != 60
            or type(task.policy_version) is not int
            or task.policy_version <= 0
        ):
            raise TaskNotEligible("triage_task_envelope_invalid")

        try:
            request, signal = _validate_request_event(session, task)
            team = CanonicalLockCoordinator(session).lock_team(task.team_id)
            if team.status != "active":
                raise TaskNotEligible("triage_team_not_active")
            _validate_team_policy(session, team, signal, task, request)
            _require_intake_witness(
                session,
                team_id=team.id,
                signal=signal,
                as_of=request.task_as_of,
            )
            return team
        except TaskNotFinalizable as error:
            raise TaskNotEligible(str(error)) from error
        except TriageReceiptError as error:
            raise TaskNotEligible(error.reason) from error

    @staticmethod
    def _validate_operator_admission(
        session: Session,
        task: Task,
        *,
        allow_completed: bool = False,
        snapshot_store: SnapshotStore | None = None,
        session_factory: sessionmaker[Session] | None = None,
        require_current: bool = True,
    ) -> Team:
        """Validate an approval Task under the canonical parent/child lock order.

        Task must already be locked by its caller. Team is then acquired with
        NO KEY UPDATE before any LearningChange or KnowledgeItem row locks.
        scalar_with_lock refreshes identity-map state on both execution paths.
        """
        if (
            task.task_type != _OPERATOR_TASK_TYPE
            or isinstance(task.attempt_count, bool)
            or not isinstance(task.attempt_count, int)
            or task.attempt_count < 0
            or task.attempt_count > task.max_attempts
            or task.objective_id is not None
            or task.plan_id is not None
            or task.plan_action_id is not None
            or task.allowed_writes != _OPERATOR_ALLOWED_WRITES
            or task.max_attempts != _OPERATOR_MAX_ATTEMPTS
            or (task.completed_at is not None and not allow_completed)
            or not isinstance(task.budget, dict)
            or set(task.budget) != {"max_tool_calls", "max_cost_usd"}
        ):
            raise TaskNotEligible("operator_task_shape_invalid")

        team = scalar_with_lock(
            session,
            select(Team).where(Team.id == task.team_id),
            model=Team,
            lock_mode=RowLockMode.NO_KEY_UPDATE,
            test_lock_sql=(
                "SELECT * FROM watch_test_locks.lock_team_mode(:id, :lock_mode)"
            ),
            params={
                "id": task.team_id,
                "lock_mode": RowLockMode.NO_KEY_UPDATE.value,
            },
        )
        if team is None:
            raise TaskNotEligible("team_not_found")

        max_tool_calls = task.budget.get("max_tool_calls")
        max_cost_usd = task.budget.get("max_cost_usd")
        if (
            isinstance(max_tool_calls, bool)
            or not isinstance(max_tool_calls, int)
            or max_tool_calls != 0
            or isinstance(max_cost_usd, bool)
            or not isinstance(max_cost_usd, (int, float))
            or max_cost_usd != 0
        ):
            raise TaskNotEligible("operator_task_shape_invalid")

        request_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == task.id,
                    Event.type == _OPERATOR_REQUEST_EVENT_TYPE,
                )
            )
        )
        if len(request_events) != 1 or not isinstance(
            request_events[0].payload, dict
        ):
            raise TaskNotEligible("operator_task_request_event_invalid")

        try:
            request_payload = parse_request_event_payload(
                request_events[0].payload,
                team_id=task.team_id,
                policy_version=task.policy_version,
            )
        except OperatorApprovalValidationError as error:
            raise TaskNotEligible(error.reason) from error

        decision = request_payload.decision
        quality_assessment_id_value = (
            str(request_payload.quality_assessment_id)
            if request_payload.quality_assessment_id is not None
            else None
        )
        quality_assessment_hash = request_payload.quality_assessment_hash
        learning_change_id = request_payload.learning_change_id

        learning_changes: dict[UUID, LearningChange] = {}
        for change_id in sorted({learning_change_id}):
            locked_change = scalar_with_lock(
                session,
                select(LearningChange).where(
                    LearningChange.id == change_id,
                    LearningChange.team_id == task.team_id,
                ),
                model=LearningChange,
                lock_mode=RowLockMode.UPDATE,
            )
            if locked_change is not None:
                learning_changes[change_id] = locked_change
        learning_change = learning_changes.get(learning_change_id)
        if (
            learning_change is None
            or not is_supported_learning_change(
                target_kind=learning_change.target_kind,
                operation=learning_change.operation,
                target_id=learning_change.target_id,
            )
        ):
            raise TaskNotEligible("operator_task_request_target_invalid")

        if (
            decision == "accept"
            and learning_change.operation in {"retire", "supersede"}
            and (snapshot_store is None or session_factory is None)
        ):
            raise TaskNotEligible(
                "operator_lifecycle_snapshot_context_missing"
            )

        proposal_state = learning_change.proposed_state
        if not isinstance(proposal_state, dict):
            raise TaskNotEligible("operator_task_request_target_invalid")
        knowledge_item_ids: set[UUID] = set()
        if learning_change.target_id is not None:
            knowledge_item_ids.add(learning_change.target_id)
        for field in ("supersedes_item_id", "successor_knowledge_item_id"):
            raw_id = proposal_state.get(field)
            if raw_id is None:
                continue
            try:
                item_id = UUID(raw_id)
            except (TypeError, ValueError, AttributeError) as error:
                raise TaskNotEligible(
                    "operator_task_request_target_invalid"
                ) from error
            if not isinstance(raw_id, str) or str(item_id) != raw_id:
                raise TaskNotEligible("operator_task_request_target_invalid")
            knowledge_item_ids.add(item_id)

        for item_id in sorted(knowledge_item_ids):
            item = scalar_with_lock(
                session,
                select(KnowledgeItem).where(
                    KnowledgeItem.id == item_id,
                    KnowledgeItem.team_id == task.team_id,
                ),
                model=KnowledgeItem,
                lock_mode=RowLockMode.UPDATE,
            )
            if item is None:
                raise TaskNotEligible("operator_task_request_target_invalid")
        if (
            decision == "accept"
            and learning_change.operation not in {"revalidate", "retire", "supersede"}
        ):
            from core.knowledge_quality import (
                KnowledgeQualityAssessmentError,
                require_recorded_assessment,
            )

            try:
                assessment = require_recorded_assessment(
                    session, learning_change, require_task_done=True
                )
            except KnowledgeQualityAssessmentError as error:
                raise TaskNotEligible(str(error)) from error
            if (
                str(assessment.id) != quality_assessment_id_value
                or assessment.assessment_payload_hash != quality_assessment_hash
            ):
                raise TaskNotEligible("operator_quality_assessment_binding_invalid")
        elif (
            decision == "accept"
            and learning_change.operation in {"retire", "supersede"}
        ):
            from core.knowledge_lifecycle import (
                KnowledgeLifecycleAssessmentError,
            )
            from core.knowledge_lifecycle import (
                require_recorded_assessment as require_lifecycle_assessment,
            )

            if snapshot_store is None or session_factory is None:
                raise TaskNotEligible(
                    "operator_lifecycle_snapshot_context_missing"
                )

            try:
                lifecycle_assessment = require_lifecycle_assessment(
                    session,
                    learning_change,
                    snapshot_store,
                    session_factory,
                    require_task_done=True,
                    require_current=require_current,
                )
            except KnowledgeLifecycleAssessmentError as error:
                raise TaskNotEligible(str(error)) from error
            approval_binding = request_payload.approval_binding
            if (
                quality_assessment_id_value is not None
                or quality_assessment_hash is not None
                or not isinstance(approval_binding, dict)
                or approval_binding.get("assessment_type") != "knowledge_lifecycle"
                or approval_binding.get("assessment_id")
                != str(lifecycle_assessment.id)
                or approval_binding.get("assessment_payload_hash")
                != lifecycle_assessment.payload_hash
            ):
                raise TaskNotEligible(
                    "operator_lifecycle_assessment_binding_invalid"
                )

        if request_payload.schema_version == 3:
            from core.knowledge_approval import (
                KnowledgeApprovalBindingError,
                build_approval_binding,
            )

            try:
                expected_binding = build_approval_binding(
                    session,
                    learning_change,
                    operator_id=request_payload.operator_id,
                    approval_policy_version=task.policy_version,
                    require_assessment=decision == "accept",
                    require_current=(
                        require_current and learning_change.status == "proposed"
                    ),
                    snapshot_store=snapshot_store,
                    session_factory=session_factory,
                )
            except KnowledgeApprovalBindingError as error:
                raise TaskNotEligible(str(error)) from error
            if expected_binding != request_payload.approval_binding:
                raise TaskNotEligible("operator_approval_binding_invalid")

        return team

    def finalize(self, observation: TerminalObservation) -> FinalizationResult:
        """Commit one terminal `task_execution` Outcome for a running Task.

        The Outcome, terminal Task status, `completed_at`, and terminal Events
        commit in one transaction. Attempt-number fencing rejects stale results.
        """
        self._validate_observation(observation)
        payload = self._observation_payload(observation)
        content = _canonical_json(payload).encode("utf-8")

        # Snapshot storage is content-addressed and immutable, so writing it
        # before the transaction is safe: a failed commit may leave an
        # unreferenced object, and a retry reuses it (ADR-0030 §4).
        snapshot_ref, observation_hash = self._store_snapshot(content)
        finalization_transaction_started = time.monotonic()

        with self._session_factory.begin() as session:
            triage_success = (
                observation.result_category == "success_signal_triaged"
            )
            requested_task_type = session.scalar(
                select(Task.task_type).where(Task.id == observation.task_id)
            )
            coordinator: CanonicalLockCoordinator | None = None
            task: Task | None
            if triage_success or requested_task_type == "apply_decay":
                coordinator = CanonicalLockCoordinator(session)
                try:
                    task = coordinator.lock_task(observation.task_id)
                except LockAcquisitionError as error:
                    if str(error) == "task_not_found":
                        raise TaskNotFound(
                            f"Task {observation.task_id} does not exist"
                        ) from error
                    raise TaskNotFinalizable(str(error)) from error
            else:
                task = ObjectiveService._lock_task(session, observation.task_id)
            if task is None:
                raise TaskNotFound(f"Task {observation.task_id} does not exist")

            if (
                observation.result_category == "success_update_thread_committed"
                and task.task_type != "update_thread"
            ):
                raise TaskNotFinalizable(
                    "update_thread_result_wrong_task_type"
                )

            if self._is_r6g_evaluation_task(session, task):
                self._validate_evaluation_task_request(session, task)
            if self._is_knowledge_quality_task(session, task):
                self._validate_knowledge_quality_task_request(
                    session,
                    task,
                    require_proposed=(
                        task.status == "running"
                        and observation.result_category
                        in _KNOWLEDGE_QUALITY_SUCCESS_CATEGORIES
                    ),
                )
            if self._is_knowledge_revalidation_task(session, task):
                self._validate_knowledge_revalidation_task_shell(session, task)
                if (
                    observation.result_category
                    in _KNOWLEDGE_REVALIDATION_SUCCESS_CATEGORIES
                ):
                    if self._snapshot_store is None:
                        raise TaskNotFinalizable(
                            "knowledge_revalidation_snapshot_store_required"
                        )
                    self._validate_knowledge_revalidation_task_request(
                        session,
                        task,
                        require_proposed=task.status == "running",
                        require_current=task.status == "running",
                    )
            if self._is_knowledge_lifecycle_task(session, task):
                self._validate_knowledge_lifecycle_task_shell(session, task)
                if (
                    observation.result_category
                    in _KNOWLEDGE_LIFECYCLE_SUCCESS_CATEGORIES
                ) and task.status == "running":
                    if self._snapshot_store is None:
                        raise TaskNotFinalizable(
                            "knowledge_lifecycle_snapshot_store_required"
                        )
                    self._validate_knowledge_lifecycle_task_request(
                        session, task, require_proposed=True
                    )
            if (
                observation.result_category == "success_knowledge_reviewed"
                and task.task_type != "review_knowledge"
            ):
                raise TaskNotFinalizable("knowledge_review_result_wrong_task_type")

            review_event: Event | None = None

            if observation.result_category in _KNOWLEDGE_QUALITY_SUCCESS_CATEGORIES:
                self._validate_knowledge_quality_result(
                    session,
                    task,
                    observation,
                    allow_completed=task.status == "done",
                )
            elif observation.knowledge_quality_assessment_id is not None:
                raise TaskNotFinalizable("knowledge_quality_assessment_id_not_allowed")

            if (
                observation.result_category
                in _KNOWLEDGE_REVALIDATION_SUCCESS_CATEGORIES
            ):
                self._validate_knowledge_revalidation_result(
                    session,
                    task,
                    observation,
                    allow_completed=task.status == "done",
                )
            elif observation.knowledge_revalidation_assessment_id is not None:
                raise TaskNotFinalizable(
                    "knowledge_revalidation_assessment_id_not_allowed"
                )

            if (
                observation.result_category
                in _KNOWLEDGE_LIFECYCLE_SUCCESS_CATEGORIES
            ):
                self._validate_knowledge_lifecycle_result(
                    session,
                    task,
                    observation,
                    allow_completed=task.status == "done",
                )
            elif observation.knowledge_lifecycle_assessment_id is not None:
                raise TaskNotFinalizable(
                    "knowledge_lifecycle_assessment_id_not_allowed"
                )

            if (
                observation.result_category
                in _LEARNING_CHANGE_DECISION_SUCCESS_CATEGORIES
            ):
                self._validate_learning_change_decision_result(
                    session,
                    task,
                    observation,
                    allow_completed=task.status == "done",
                )
            elif task.task_type == _OPERATOR_TASK_TYPE:
                if observation.result_category in _SUCCESS_CATEGORIES:
                    raise TaskNotFinalizable(
                        "operator_task_requires_learning_change_decision"
                    )
                expected_operator_observation = (
                    self._committed_operator_decision_observation(session, task)
                )
                if expected_operator_observation is not None:
                    if (
                        expected_operator_observation.result_category
                        in _SUCCESS_CATEGORIES
                    ):
                        raise TaskNotFinalizable(
                            "operator_decision_requires_success_finalization"
                        )
                    if expected_operator_observation != observation:
                        raise TaskNotFinalizable(
                            "operator_conflict_failure_observation_mismatch"
                        )

            if (
                observation.result_category == "success_team_activated"
                and task.task_type != "activate_team"
            ):
                raise TaskNotFinalizable("activate_team_result_wrong_task_type")
            if task.task_type == "activate_team":
                if observation.result_category not in {
                    "success_team_activated", "terminal_failure"
                }:
                    raise TaskNotFinalizable("activate_team_result_category_invalid")
                if observation.result_category == "success_team_activated":
                    from core.team_activation import (
                        ActivateTeamError,
                        validate_activate_team_terminal,
                    )

                    try:
                        validate_activate_team_terminal(
                            session,
                            task,
                            observation,
                            allow_completed=task.status in _TERMINAL_STATUSES,
                        )
                    except ActivateTeamError as error:
                        raise TaskNotFinalizable(error.reason) from error

            if task.task_type == _OPERATOR_UPDATE_TASK_TYPE:
                if observation.result_category not in {
                    "success_operator_update_committed", "terminal_failure"
                }:
                    raise TaskNotFinalizable("operator_update_result_category_invalid")
                self._validate_operator_update_result(
                    session,
                    task,
                    observation,
                    allow_completed=task.status in _TERMINAL_STATUSES,
                )
            if task.task_type == "update_thread":
                self._validate_update_thread_result(
                    session, task, observation
                )
            if triage_success and task.task_type != "triage_signal":
                raise TaskNotFinalizable("triage_result_wrong_task_type")
            if (
                task.task_type == "triage_signal"
                and observation.result_category in _SUCCESS_CATEGORIES
                and not triage_success
            ):
                raise TaskNotFinalizable("triage_task_requires_triage_result")

            prior = self._prior_terminal(session, task.id)
            if prior is not None:
                self._verify_terminal_evaluation_request(
                    session, task, prior, observation
                )
                return self._replay(session, task, prior, payload, observation)

            # A terminal Task without its Outcome is the invariant violation
            # ADR-0030 §4 forbids, not an ordinary eligibility failure.
            if task.status in _TERMINAL_STATUSES:
                raise TaskNotFinalizable("recorded_terminal_outcome_corrupt")
            if task.status != "running":
                raise TaskNotFinalizable("task_not_running")
            if observation.attempt != task.attempt_count:
                raise TaskNotFinalizable("stale_attempt")

            decay_commit = None
            if task.task_type == "apply_decay":
                if observation.result_category == "success_decay_applied":
                    if (
                        coordinator is None
                        or self._snapshot_store is None
                        or observation.decay_execution is None
                    ):
                        raise TaskNotFinalizable(
                            "decay_finalization_prerequisite_missing"
                        )
                    from core.decay_executor import finalize_decay_in_session

                    decay_commit = finalize_decay_in_session(
                        session,
                        coordinator=coordinator,
                        task=task,
                        observation=observation.decay_execution,
                        snapshot_store=self._snapshot_store,
                        transaction_started=finalization_transaction_started,
                    )
                elif observation.result_category not in {
                    "terminal_failure", "terminal_stopped"
                }:
                    raise TaskNotFinalizable("apply_decay_result_category_invalid")
            elif observation.result_category in {
                "success_decay_applied", "terminal_stopped"
            }:
                raise TaskNotFinalizable("decay_result_wrong_task_type")

            if triage_success:
                from core.triage_finalizer import finalize_triage_in_session

                finalize_triage_in_session(
                    session,
                    coordinator=CanonicalLockCoordinator(session),
                    task=task,
                    observation=observation,
                )
            if observation.result_category == "success_knowledge_reviewed":
                review_event = self._commit_due_knowledge_reviews(
                    session, task, observation
                )
                session.add(review_event)
            if (
                task.task_type == "evaluate_outcome"
                and observation.result_category in _SUCCESS_CATEGORIES
                and observation.result_category not in _EVALUATION_SUCCESS_CATEGORIES
            ):
                raise TaskNotFinalizable(
                    "evaluation_task_requires_evaluation_result"
                )
            if (
                task.task_type == "propose_learning_change"
                and observation.result_category in _SUCCESS_CATEGORIES
                and observation.result_category
                not in _LEARNING_CHANGE_SUCCESS_CATEGORIES
            ):
                raise TaskNotFinalizable(
                    "learning_change_task_requires_learning_change_result"
                )
            if (
                task.task_type == _KNOWLEDGE_QUALITY_TASK_TYPE
                and observation.result_category in _SUCCESS_CATEGORIES
                and observation.result_category
                not in _KNOWLEDGE_QUALITY_SUCCESS_CATEGORIES
            ):
                raise TaskNotFinalizable(
                    "knowledge_quality_task_requires_assessment_result"
                )
            if (
                task.task_type == _KNOWLEDGE_REVALIDATION_TASK_TYPE
                and observation.result_category in _SUCCESS_CATEGORIES
                and observation.result_category
                not in _KNOWLEDGE_REVALIDATION_SUCCESS_CATEGORIES
            ):
                raise TaskNotFinalizable(
                    "knowledge_revalidation_task_requires_assessment_result"
                )
            if (
                task.task_type == _KNOWLEDGE_LIFECYCLE_TASK_TYPE
                and observation.result_category in _SUCCESS_CATEGORIES
                and observation.result_category
                not in _KNOWLEDGE_LIFECYCLE_SUCCESS_CATEGORIES
            ):
                raise TaskNotFinalizable(
                    "knowledge_lifecycle_task_requires_assessment_result"
                )
            if (
                task.task_type == "review_knowledge"
                and observation.result_category in _SUCCESS_CATEGORIES
                and observation.result_category
                not in _KNOWLEDGE_REVIEW_SUCCESS_CATEGORIES
            ):
                raise TaskNotFinalizable(
                    "review_task_requires_knowledge_review_result"
                )
            if observation.result_category in _EVALUATION_SUCCESS_CATEGORIES:
                self._validate_evaluation_result(session, task, observation)
            elif observation.evaluation_id is not None:
                raise TaskNotFinalizable("evaluation_id_not_allowed")
            if observation.result_category in _CONTROL_TASK_SUCCESS_CATEGORIES:
                self._validate_control_task_result(
                    session,
                    task,
                    observation,
                    allow_completed=task.status == "done",
                )
            elif (
                observation.strategy_event_id is not None
                or observation.plan_id is not None
                or observation.plan_event_id is not None
            ):
                raise TaskNotFinalizable("control_task_result_id_not_allowed")
            if observation.result_category in _LEARNING_CHANGE_SUCCESS_CATEGORIES:
                self._validate_learning_change_result(session, task, observation)
            elif (
                observation.result_category
                not in _LEARNING_CHANGE_DECISION_SUCCESS_CATEGORIES
                and observation.learning_change_id is not None
            ):
                raise TaskNotFinalizable("learning_change_id_not_allowed")

            outcome = Outcome(
                id=uuid4(),
                team_id=task.team_id,
                subject_kind="task",
                subject_id=task.id,
                outcome_type="task_execution",
                expected=None,
                observation_snapshot_ref=snapshot_ref,
                observation_hash=observation_hash,
                observed_at=observation.observed_at,
                recorded_by_task_id=task.id,
            )
            session.add(outcome)

            triage_signal_id: str | None = None
            triage_disposition: str | None = None
            if triage_success:
                triage_observation = observation.signal_triage
                if triage_observation is None:
                    raise TaskNotFinalizable("triage_observation_missing")
                triage_signal_id = str(triage_observation.signal_id)
                triage_disposition = triage_observation.disposition
            event_types = (
                ("task_completed",)
                if observation.result_category in _SUCCESS_CATEGORIES
                else ("task_stopped",)
                if observation.result_category == "terminal_stopped"
                else ("task_attempt_failed", "task_failed")
            )
            events = (
                ([decay_commit.event] if decay_commit is not None else [])
                + ([review_event] if review_event is not None else [])
            ) + [
                ObjectiveService._add_event(
                    session,
                    task.id,
                    event_type,
                    (
                        {
                            "schema_version": 1,
                            "from_status": "running",
                            "to_status": "done",
                            "attempt_count": observation.attempt,
                            "result_category": "success_signal_triaged",
                            "failure_reason": None,
                            "outcome_id": str(outcome.id),
                            "observation_snapshot_ref": snapshot_ref,
                            "observation_hash": observation_hash,
                            "signal_id": triage_signal_id,
                            "disposition": triage_disposition,
                            "completed_at": _timestamp(observation.observed_at),
                        }
                        if triage_success
                        else {
                            "from_status": "running",
                            "to_status": (
                                "done"
                                if observation.result_category in _SUCCESS_CATEGORIES
                                else "stopped"
                                if observation.result_category == "terminal_stopped"
                                else "failed"
                            ),
                            "attempt_count": task.attempt_count,
                            "result_category": observation.result_category,
                            "failure_reason": observation.failure_reason,
                            **(
                                {
                                    "stopped_reason": observation.stopped_reason,
                                    "completed_at": _timestamp(observation.observed_at),
                                }
                                if observation.result_category == "terminal_stopped"
                                else {}
                            ),
                            "outcome_id": str(outcome.id),
                            "observation_snapshot_ref": snapshot_ref,
                            "observation_hash": observation_hash,
                        **(
                            {"evaluation_id": str(observation.evaluation_id)}
                            if observation.evaluation_id is not None
                            else {}
                        ),
                        **(
                            {"learning_change_id": str(observation.learning_change_id)}
                            if observation.learning_change_id is not None
                            else {}
                        ),
                        **(
                            {"strategy_event_id": str(observation.strategy_event_id)}
                            if observation.strategy_event_id is not None
                            else {}
                        ),
                        **(
                            {"plan_id": str(observation.plan_id)}
                            if observation.plan_id is not None
                            else {}
                        ),
                        **(
                            {"plan_event_id": str(observation.plan_event_id)}
                            if observation.plan_event_id is not None
                            else {}
                        ),
                        **(
                            {
                                "knowledge_quality_assessment_id": str(
                                    observation.knowledge_quality_assessment_id
                                )
                            }
                            if observation.knowledge_quality_assessment_id is not None
                            else {}
                        ),
                        **(
                            {
                                "knowledge_revalidation_assessment_id": str(
                                    observation.knowledge_revalidation_assessment_id
                                )
                            }
                            if (
                                observation.knowledge_revalidation_assessment_id
                                is not None
                            )
                            else {}
                        ),
                        **(
                            {
                                "knowledge_lifecycle_assessment_id": str(
                                    observation.knowledge_lifecycle_assessment_id
                                )
                            }
                            if observation.knowledge_lifecycle_assessment_id is not None
                            else {}
                        ),
                        }
                    ),
                )
                for event_type in event_types
            ]

            if observation.result_category in _SUCCESS_CATEGORIES:
                task.status = "done"
                task.completed_at = observation.observed_at
            elif observation.result_category == "terminal_stopped":
                task.status = "stopped"
                task.completed_at = observation.observed_at
            else:
                task.status = "failed"
                task.completed_at = None

            if task.task_type == "apply_decay":
                from core.decay_executor import maybe_inject_decay_fault
                maybe_inject_decay_fault("before_outcome_task_update")
            session.flush()

            if task.task_type == "ingest_source" and task.plan_id is not None:
                self._create_evaluation_task_request(
                    session, task, outcome, observation.result_category
                )
                session.flush()
            if (
                task.task_type == "propose_learning_change"
                and observation.result_category == "success_learning_change_proposed"
            ):
                learning_change = session.get(
                    LearningChange, observation.learning_change_id
                )
                if learning_change is None:
                    raise TaskNotFinalizable(
                        "learning_change_not_found_for_quality_task"
                    )
                if learning_change.operation == "revalidate":
                    self._create_knowledge_revalidation_task_request(
                        session, task, learning_change
                    )
                elif learning_change.operation in {"retire", "supersede"}:
                    self._create_knowledge_lifecycle_task_request(
                        session, task, learning_change
                    )
                else:
                    self._create_knowledge_quality_task_request(
                        session, task, learning_change
                    )
                session.flush()

            if (
                task.task_type == "apply_decay"
                and observation.result_category == "success_decay_applied"
            ):
                from core.decay_executor import check_decay_transaction_duration

                check_decay_transaction_duration(finalization_transaction_started)

            return FinalizationResult(
                task_id=task.id,
                status=task.status,
                attempt_count=task.attempt_count,
                event_ids=tuple(event.id for event in events),
                outcome_id=outcome.id,
            )

    @staticmethod
    def _commit_due_knowledge_reviews(
        session: Session, task: Task, observation: TerminalObservation
    ) -> Event:
        """Commit due KnowledgeItem status transitions within Task finalization."""
        budget = task.budget
        if (
            task.task_type != "review_knowledge"
            or task.allowed_writes != ["KnowledgeItem"]
            or task.objective_id is not None
            or task.plan_id is not None
            or task.plan_action_id is not None
            or not isinstance(budget, dict)
            or isinstance(budget.get("max_tool_calls"), bool)
            or budget.get("max_tool_calls") != 0
            or isinstance(budget.get("max_cost_usd"), bool)
            or budget.get("max_cost_usd") != 0
            or isinstance(budget.get("deadline_seconds"), bool)
            or not isinstance(budget.get("deadline_seconds"), int)
            or budget["deadline_seconds"] < 1
        ):
            raise TaskNotFinalizable("knowledge_review_task_shape_invalid")

        team = session.scalar(
            select(Team).where(Team.id == task.team_id).with_for_update()
        )
        if team is None or team.status != "active":
            raise TaskNotFinalizable("knowledge_review_team_not_active")
        policy = session.scalar(
            select(TeamPolicy).where(
                TeamPolicy.team_id == task.team_id,
                TeamPolicy.version == task.policy_version,
            )
        )
        if policy is None:
            raise TaskNotFinalizable("knowledge_review_policy_missing")

        now_utc = observation.observed_at.astimezone(timezone.utc)
        due_items = list(
            session.scalars(
                select(KnowledgeItem)
                .where(
                    KnowledgeItem.team_id == task.team_id,
                    KnowledgeItem.status == "active",
                    KnowledgeItem.review_after.is_not(None),
                    KnowledgeItem.review_after <= now_utc,
                )
                .order_by(KnowledgeItem.id)
                .with_for_update()
            )
        )

        from core.knowledge_index import _accepted_learning_change_is_canonical

        reviewed: list[dict[str, Any]] = []
        for item in due_items:
            try:
                reconstruct_knowledge_item_history(session, item)
            except KnowledgeHistoryError as error:
                raise TaskNotFinalizable(
                    f"knowledge_review_history_invalid:{error.reason}"
                ) from error
            learning_change = session.get(
                LearningChange, item.current_learning_change_id
            )
            if learning_change is None or not _accepted_learning_change_is_canonical(
                session, item, learning_change
            ):
                raise TaskNotFinalizable("knowledge_review_canonical_state_invalid")
            review_after = item.review_after
            if (
                review_after is None
                or review_after.tzinfo is None
                or review_after.utcoffset() is None
                or review_after.astimezone(timezone.utc) > now_utc
            ):
                raise TaskNotFinalizable("knowledge_review_due_boundary_changed")
            reviewed.append(
                {
                    "knowledge_item_id": str(item.id),
                    "version": item.version,
                    "review_after": review_after.astimezone(timezone.utc).isoformat(),
                    "origin_learning_change_id": str(item.origin_learning_change_id),
                    "current_learning_change_id": str(item.current_learning_change_id),
                }
            )
            item.status = "needs_review"
            item.updated_at = now_utc

        return Event(
            id=uuid4(),
            task_id=task.id,
            type="knowledge_items_reviewed",
            payload={
                "schema_version": 1,
                "team_id": str(task.team_id),
                "task_id": str(task.id),
                "attempt_count": task.attempt_count,
                "reviewed_at": now_utc.isoformat(),
                "items": reviewed,
            },
            created_at=now_utc,
        )

    def execute_apply_decay(self, task_id: UUID) -> FinalizationResult:
        """Execute one immutable apply_decay Task through atomic
        TaskRuntime finalization.
        """
        snapshot_store = self._snapshot_store
        if snapshot_store is None:
            raise TaskNotEligible("decay_snapshot_store_required")
        from core.decay_executor import (
            DecayConfidenceStaleError,
            DecayEpochSupersededError,
            DecayExecutionLimitExceededError,
            DecayExecutionStaleError,
            DecayIntegrityError,
            DecayTaskSupersededError,
            classify_postgres_error,
            plan_decay_execution,
        )

        def prior_observation(task: Task, outcome: Outcome) -> TerminalObservation:
            if (
                outcome.observation_snapshot_ref is None
                or outcome.observation_hash is None
            ):
                raise TaskNotFinalizable("recorded_terminal_outcome_corrupt")
            try:
                content = snapshot_store.read(outcome.observation_snapshot_ref)
                if (
                    "sha256:" + hashlib.sha256(content).hexdigest()
                    != outcome.observation_hash
                ):
                    raise TaskNotFinalizable("recorded_terminal_outcome_corrupt")
                stored = json.loads(content.decode("utf-8"))
                category = stored["result_category"]
                execution_payload = stored.get("decay_execution")
                execution = (
                    DecayExecutionObservation(**execution_payload)
                    if isinstance(execution_payload, dict)
                    else None
                )
                observed_at = datetime.fromisoformat(
                    stored["observed_at"].replace("Z", "+00:00")
                )
                return TerminalObservation(
                    task_id=task.id,
                    attempt=stored["attempt"],
                    result_category=category,
                    observed_at=observed_at,
                    failure_reason=stored.get("failure_reason"),
                    decay_execution=execution,
                    stopped_reason=stored.get("stopped_reason"),
                )
            except TaskNotFinalizable:
                raise
            except (
                KeyError,
                TypeError,
                ValueError,
                UnicodeDecodeError,
                json.JSONDecodeError,
            ) as error:
                raise TaskNotFinalizable("recorded_terminal_outcome_corrupt") from error

        def terminal_failure(attempt: int, reason: str) -> FinalizationResult:
            result = self.report_failure(
                FailureObservation(
                    task_id=task_id,
                    attempt=attempt,
                    observed_at=datetime.now(timezone.utc),
                    reason=reason,
                    retryable=False,
                )
            )
            if result.terminal is None:
                raise TaskNotFinalizable("decay_failure_finalization_missing")
            return result.terminal

        with self._session_factory() as session:
            task = session.get(Task, task_id)
            if task is None:
                raise TaskNotFound(f"Task {task_id} does not exist")
            if task.task_type != "apply_decay":
                raise TaskNotEligible("unsupported_task_type")
            current_status = task.status
            attempt = task.attempt_count
            if current_status in _TERMINAL_STATUSES:
                prior = self._prior_terminal(session, task.id)
                if prior is None:
                    raise TaskNotFinalizable("recorded_terminal_outcome_corrupt")
                replay = prior_observation(task, prior)
            else:
                replay = None

        if replay is not None:
            return self.finalize(replay)
        if current_status == "pending":
            try:
                attempt = self.admit(task_id).attempt_count
            except TaskNotEligible as error:
                if str(error) != "task_not_pending":
                    raise
                with self._session_factory() as session:
                    task = session.get(Task, task_id)
                    if task is None:
                        raise TaskNotFound(f"Task {task_id} does not exist")
                    if task.status == "running":
                        attempt = task.attempt_count
                    elif task.status in _TERMINAL_STATUSES:
                        prior = self._prior_terminal(session, task.id)
                        if prior is None:
                            raise TaskNotFinalizable(
                                "recorded_terminal_outcome_corrupt"
                            )
                        replay = prior_observation(task, prior)
                    else:
                        raise TaskNotEligible(
                            "decay_task_not_pending_or_running"
                        ) from error
                if replay is not None:
                    return self.finalize(replay)
        elif current_status != "running":
            raise TaskNotEligible("decay_task_not_pending_or_running")

        for _ in range(3):
            try:
                with self._session_factory() as session:
                    task = session.get(Task, task_id)
                    if task is None:
                        raise TaskNotFound(f"Task {task_id} does not exist")
                    if task.status in _TERMINAL_STATUSES:
                        prior = self._prior_terminal(session, task.id)
                        if prior is None:
                            raise TaskNotFinalizable(
                                "recorded_terminal_outcome_corrupt"
                            )
                        replay = prior_observation(task, prior)
                    else:
                        replay = None
                        stop_result, execution = plan_decay_execution(
                            session, task, snapshot_store
                        )
                if replay is not None:
                    return self.finalize(replay)
                if stop_result is not None:
                    return self.finalize(
                        TerminalObservation(
                            task_id=task_id,
                            attempt=attempt,
                            result_category="terminal_stopped",
                            observed_at=datetime.now(timezone.utc),
                            stopped_reason=stop_result,
                        )
                    )
                if execution is None:
                    raise TaskNotFinalizable("decay_execution_observation_missing")
                return self.finalize(
                    TerminalObservation(
                        task_id=task_id,
                        attempt=attempt,
                        result_category="success_decay_applied",
                        observed_at=datetime.fromisoformat(
                            execution.as_of.replace("Z", "+00:00")
                        ),
                        decay_execution=execution,
                    )
                )
            except DecayTaskSupersededError:
                return self.finalize(
                    TerminalObservation(
                        task_id=task_id,
                        attempt=attempt,
                        result_category="terminal_stopped",
                        observed_at=datetime.now(timezone.utc),
                        stopped_reason="decay_task_superseded",
                    )
                )
            except DecayExecutionStaleError:
                continue
            except DecayExecutionLimitExceededError:
                return self.finalize(
                    TerminalObservation(
                        task_id=task_id,
                        attempt=attempt,
                        result_category="terminal_stopped",
                        observed_at=datetime.now(timezone.utc),
                        stopped_reason="decay_execution_limit_exceeded",
                    )
                )
            except DecayEpochSupersededError as error:
                return terminal_failure(attempt, str(error))
            except (DecayConfidenceStaleError, DecayIntegrityError) as error:
                return terminal_failure(attempt, str(error))
            except DBAPIError as error:
                with self._session_factory() as probe:
                    isolation = str(
                        probe.execute(
                            select(func.current_setting("transaction_isolation"))
                        ).scalar_one()
                    )
                classification = classify_postgres_error(
                    error, transaction_isolation=isolation
                )
                if classification in {"retryable_lock", "retryable_serialization"}:
                    continue
                return terminal_failure(attempt, classification)

        return terminal_failure(attempt, "decay_execution_stale_retry_exhausted")

    def report_failure(self, failure: FailureObservation) -> FailureResult:
        """Record one worker-reported attempt failure.

        A retryable failure with starts remaining returns the Task to `pending`
        with `task_attempt_failed` and `task_retry_scheduled` in one atomic
        transaction, and creates no Outcome or Snapshot. Every other case
        delegates to `finalize()`, the single terminal Outcome path, so the
        terminal Outcome, Snapshot, Events, and status are never written here.

        The retry decision is taken under the Task-row lock, so competing
        reports cannot both schedule a retry or schedule a retry after a
        terminal result has been committed. The decision transaction is
        released before delegating, because writing the observation Snapshot
        must not happen inside an open database transaction; `finalize()`
        revalidates status and attempt under its own lock.
        """
        self._validate_failure(failure)

        with self._session_factory.begin() as session:
            task = ObjectiveService._lock_task(session, failure.task_id)
            if task is None:
                raise TaskNotFound(f"Task {failure.task_id} does not exist")

            terminal_recorded = self._prior_terminal(session, task.id) is not None
            # A retry is possible only for a running Task on the attempt that
            # was admitted, with the pinned start limit not yet reached.
            retry_possible = (
                failure.retryable
                and failure.attempt == task.attempt_count
                and task.attempt_count < task.max_attempts
            )

            # A committed terminal result wins, and a terminal status with no
            # Outcome is recorded-state corruption. Both are reported by the
            # terminal path below, never repaired or retried here.
            if not terminal_recorded and task.status not in _TERMINAL_STATUSES:
                # A Task still `pending` at the reported attempt may already
                # carry the durable retry disposition for that attempt. That is
                # a duplicate report, not a generic non-running state, so it is
                # rejected distinctly and never schedules a second retry.
                if task.status == "pending" and failure.attempt == task.attempt_count:
                    disposition = self._retry_disposition(
                        session, task.id, failure.attempt
                    )
                    if disposition == "corrupt":
                        raise TaskNotFinalizable("recorded_retry_events_corrupt")
                    if disposition == "committed":
                        raise TaskNotFinalizable("retry_already_scheduled")
                if task.status != "running":
                    raise TaskNotFinalizable("task_not_running")
                if failure.attempt != task.attempt_count:
                    raise TaskNotFinalizable("stale_attempt")
                if retry_possible:
                    task.status = "pending"
                    payload = {
                        "from_status": "running",
                        "to_status": "pending",
                        "attempt_count": task.attempt_count,
                        "result_category": "retryable_failure",
                        "failure_reason": failure.reason,
                    }
                    events = [
                        ObjectiveService._add_event(
                            session, task.id, event_type, payload
                        )
                        for event_type in _RETRY_EVENTS
                    ]
                    session.flush()

                    return FailureResult(
                        task_id=task.id,
                        retry_scheduled=True,
                        status=task.status,
                        attempt_count=task.attempt_count,
                        event_ids=tuple(event.id for event in events),
                    )

        # Non-retryable failures, exhausted retries, terminal-state corruption,
        # and repeats of a committed terminal result all resolve through the
        # single Checkpoint 2A finalization path. The decision transaction is
        # released first so no Snapshot write happens inside it.
        terminal = self.finalize(self._terminal_observation(failure))
        return FailureResult(
            task_id=terminal.task_id,
            retry_scheduled=False,
            status=terminal.status,
            attempt_count=terminal.attempt_count,
            event_ids=terminal.event_ids,
            terminal=terminal,
        )

    def recover_interrupted(
        self, *, now: datetime | None = None
    ) -> RecoveryResult:
        """Recover `running` Tasks whose current attempt is stale (ADR-0030 §2).

        A `running` Task whose latest `task_started` Event for its current
        attempt is strictly older than 60 seconds is interrupted. With starts
        remaining it returns to `pending` through the same durable retry
        disposition `report_failure()` uses; with attempts exhausted it
        terminalizes through the single `finalize()` path. This is a
        compare-and-set lifecycle operation on the existing runtime, not a
        second runtime or scheduler.

        Discovery is read-only. Every candidate is rechecked under the Task-row
        lock before any change, so a Task that completed, was re-admitted, or
        was already recovered by another caller is skipped rather than
        overwritten. `now` is injectable so the age comparison is deterministic
        in tests; it defaults to the current UTC time.
        """
        reference = now if now is not None else datetime.now(timezone.utc)
        if reference.tzinfo is None or reference.utcoffset() is None:
            raise TaskNotFinalizable("reference_time_not_timezone_aware")

        retried: list[UUID] = []
        failed: list[UUID] = []
        skipped: list[UUID] = []
        inconsistent: list[UUID] = []
        completed: list[UUID] = []
        self._validate_terminal_decay_recovery_state()

        for candidate in self._interrupted_candidates(reference):
            if candidate.started_at is None:
                # A `running` Task with no start Event for its current attempt
                # is inconsistent recorded state. It is surfaced, never reset
                # or given a fabricated start time.
                inconsistent.append(candidate.task_id)
                continue

            try:
                outcome = self._recover_candidate(candidate, reference)
            except DBAPIError as error:
                if self._is_transient_recovery_database_error(error):
                    skipped.append(candidate.task_id)
                    continue
                raise
            if outcome == "retried":
                retried.append(candidate.task_id)
            elif outcome == "failed":
                failed.append(candidate.task_id)
            elif outcome == "inconsistent":
                inconsistent.append(candidate.task_id)
            elif outcome == "completed":
                completed.append(candidate.task_id)
            else:
                skipped.append(candidate.task_id)

        return RecoveryResult(
            retried=tuple(retried),
            failed=tuple(failed),
            skipped=tuple(skipped),
            inconsistent=tuple(inconsistent),
            completed=tuple(completed),
        )

    def _validate_terminal_decay_recovery_state(self) -> None:
        """Resolve unknown apply_decay commits from Task status and Outcome only."""
        with self._session_factory() as session:
            tasks = list(
                session.scalars(
                    select(Task).where(Task.task_type == "apply_decay")
                )
            )
            for task in tasks:
                outcome = self._prior_terminal(session, task.id)
                if task.status in _TERMINAL_STATUSES:
                    if (
                        outcome is None
                        or outcome.team_id != task.team_id
                        or outcome.subject_kind != "task"
                        or outcome.subject_id != task.id
                        or outcome.observed_at is None
                        or (
                            task.status in {"done", "stopped"}
                            and task.completed_at != outcome.observed_at
                        )
                        or (
                            task.status == "failed"
                            and task.completed_at is not None
                        )
                    ):
                        raise TaskNotFinalizable(
                            "recorded_terminal_outcome_corrupt"
                        )
                elif outcome is not None:
                    raise TaskNotFinalizable(
                        "recorded_terminal_outcome_corrupt"
                    )


    def _interrupted_candidates(self, reference: datetime) -> list[InterruptedTask]:
        """Read-only discovery of `running` Tasks with a stale current attempt.

        The start is matched to the Task's current `attempt_count`, so an older
        start from a previous attempt cannot make a newly admitted attempt look
        stale. A `running` Task with no start for its current attempt is
        returned with `started_at=None` so it is surfaced as inconsistent.
        """
        with self._session_factory() as session:
            current_start = (
                select(
                    Event.task_id.label("task_id"),
                    func.max(Event.created_at).label("started_at"),
                )
                .join(
                    Task,
                    (Task.id == Event.task_id)
                    & (
                        Event.payload["attempt_count"].as_integer()
                        == Task.attempt_count
                    ),
                )
                .where(Event.type == "task_started")
                .group_by(Event.task_id)
                .subquery()
            )
            rows = session.execute(
                select(Task.id, Task.attempt_count, current_start.c.started_at)
                .outerjoin(current_start, current_start.c.task_id == Task.id)
                .where(Task.status == "running")
            ).all()

        candidates: list[InterruptedTask] = []
        for task_id, attempt_count, started_at in rows:
            if started_at is None:
                candidates.append(InterruptedTask(task_id, attempt_count, None))
            elif reference - started_at > _INTERRUPTION_AGE:
                candidates.append(InterruptedTask(task_id, attempt_count, started_at))
        return candidates

    def _recover_candidate(
        self, candidate: InterruptedTask, reference: datetime
    ) -> str:
        """Recheck one candidate under the Task-row lock and recover it.

        A previously committed Operator decision is finalized before considering
        retry limits. Other interrupted Tasks retain the ordinary retry/failure
        behavior. Snapshot writes and terminal commits happen after releasing
        the discovery/decision transaction.
        """
        recovered_observation: TerminalObservation | None = None
        resume_triage = False
        with self._session_factory.begin() as session:
            try:
                task = CanonicalLockCoordinator(session).lock_task(
                    candidate.task_id
                )
            except LockAcquisitionError as error:
                if str(error) == "task_not_found":
                    return "skipped"
                raise

            # Recheck under the lock: another caller may have completed,
            # re-admitted, or already recovered this Task since discovery.
            if task.task_type == "apply_decay":
                prior = self._prior_terminal(session, task.id)
                if prior is not None:
                    if (
                        task.status not in _TERMINAL_STATUSES
                        or prior.team_id != task.team_id
                        or prior.observed_at is None
                        or (
                            task.status in {"done", "stopped"}
                            and task.completed_at != prior.observed_at
                        )
                        or (task.status == "failed" and task.completed_at is not None)
                    ):
                        raise TaskNotFinalizable("recorded_terminal_outcome_corrupt")
                    return "skipped"
                if task.status in _TERMINAL_STATUSES:
                    raise TaskNotFinalizable("recorded_terminal_outcome_corrupt")
            if task.status != "running":
                return "skipped"
            if task.attempt_count != candidate.attempt:
                return "skipped"

            started_at = self._current_attempt_start(session, task)
            if started_at is None:
                return "inconsistent"
            if reference - started_at <= _INTERRUPTION_AGE:
                return "skipped"

            if task.task_type == _OPERATOR_TASK_TYPE:
                recovered_observation = (
                    self._committed_operator_decision_observation(session, task)
                )
            elif task.task_type == "triage_signal":
                resume_triage = (
                    session.scalar(
                        select(Event.id).where(
                            Event.task_id == task.id,
                            Event.type == "triage_signal_assessed",
                        ).limit(1)
                    )
                    is not None
                )
            elif task.task_type == "update_thread":
                from core.world_memory import WorldMemoryCommitService

                if self._snapshot_store is None:
                    raise TaskNotFinalizable(
                        "update_thread_snapshot_store_required"
                    )
                recovered_observation = (
                    WorldMemoryCommitService(
                        self._session_factory, self._snapshot_store
                    ).resume_update_thread_in_session(
                        session, task, task.attempt_count, recovery_at=reference
                    )
                )
            elif task.task_type == _OPERATOR_UPDATE_TASK_TYPE:
                recovered_observation = self._committed_operator_update_observation(
                    session, task
                )
            elif self._is_knowledge_revalidation_task(session, task):
                recovered_observation = (
                    self._committed_knowledge_revalidation_assessment_observation(
                        session, task
                    )
                )
            elif self._is_knowledge_lifecycle_task(session, task):
                recovered_observation = (
                    self._committed_knowledge_lifecycle_assessment_observation(
                        session, task
                    )
                )
            elif self._is_knowledge_quality_task(session, task):
                recovered_observation = (
                    self._committed_knowledge_quality_assessment_observation(
                        session, task
                    )
                )
            elif self._is_r6g_evaluation_task(session, task):
                recovered_observation = self._committed_evaluation_observation(
                    session, task
                )
            elif task.task_type in {"propose_strategy", "create_plan"}:
                recovered_observation = self._committed_control_task_observation(
                    session, task
                )

            if (
                recovered_observation is None
                and not resume_triage
                and task.attempt_count < task.max_attempts
            ):
                disposition = self._retry_disposition(
                    session, task.id, task.attempt_count
                )
                if disposition == "corrupt":
                    raise TaskNotFinalizable("recorded_retry_events_corrupt")
                if disposition == "committed":
                    # A concurrent recovery already scheduled this retry.
                    return "skipped"

                task.status = "pending"
                payload = {
                    "from_status": "running",
                    "to_status": "pending",
                    "attempt_count": task.attempt_count,
                    "result_category": "retryable_failure",
                    "failure_reason": _INTERRUPTION_REASON,
                }
                for event_type in _RETRY_EVENTS:
                    ObjectiveService._add_event(session, task.id, event_type, payload)
                session.flush()
                return "retried"

            if (
                recovered_observation is None
                and task.task_type == _OPERATOR_UPDATE_TASK_TYPE
            ):
                recovered_observation = (
                    self._record_interrupted_operator_update_failure(
                        session, task, started_at
                    )
                )
            attempt = task.attempt_count
            observed_at = started_at

        if resume_triage:
            result = self.execute_triage_signal(candidate.task_id)
            return "failed" if result.status == "failed" else "completed"

        if recovered_observation is not None:
            try:
                self.finalize(recovered_observation)
            except TaskNotFinalizable as error:
                if str(error) in _SKIPPED_FINALIZATION_REASONS:
                    return "skipped"
                raise
            return (
                "failed"
                if recovered_observation.result_category == "terminal_failure"
                else "completed"
            )

        # Attempts are exhausted: resolve through the single terminal path.
        # `observed_at` is the durable current-attempt start, so repeated or
        # concurrent recovery derives the same canonical observation and
        # replays instead of conflicting on a fresh timestamp.
        observation = TerminalObservation(
            task_id=candidate.task_id,
            attempt=attempt,
            result_category="terminal_failure",
            observed_at=observed_at,
            failure_reason=_INTERRUPTION_REASON,
        )
        try:
            self.finalize(observation)
        except TaskNotFinalizable as error:
            # A lost race is a skip; recorded-state corruption and conflicts
            # propagate unchanged, exactly as they do from `report_failure()`.
            if str(error) in _SKIPPED_FINALIZATION_REASONS:
                return "skipped"
            raise
        return "failed"

    @staticmethod
    def _is_transient_recovery_database_error(error: DBAPIError) -> bool:
        sqlstate = getattr(error.orig, "sqlstate", None) or getattr(
            error.orig, "pgcode", None
        )
        return (
            error.connection_invalidated
            or sqlstate in {"40001", "40P01", "55P03"}
            or (isinstance(error, OperationalError) and sqlstate is None)
        )

    @staticmethod
    def _committed_knowledge_quality_assessment_observation(
        session: Session, task: Task
    ) -> TerminalObservation | None:
        from core.knowledge_quality import (
            KnowledgeQualityAssessmentError,
            require_recorded_assessment,
        )

        if not TaskRuntime._is_knowledge_quality_task(session, task):
            return None
        request = TaskRuntime._validate_knowledge_quality_task_request(
            session, task, require_proposed=False
        )
        assessment = session.scalar(
            select(KnowledgeQualityAssessment).where(
                KnowledgeQualityAssessment.creating_task_id == task.id,
                KnowledgeQualityAssessment.team_id == task.team_id,
            )
        )
        if assessment is None:
            learning_change_id = UUID(request["learning_change_id"])
            learning_change = session.get(LearningChange, learning_change_id)
            if learning_change is None:
                raise TaskNotFinalizable("knowledge_quality_learning_change_missing")
            if learning_change.status == "rejected" and task.status == "running":
                started_at = TaskRuntime._current_attempt_start(session, task)
                if started_at is None:
                    raise TaskNotFinalizable("knowledge_quality_task_start_missing")
                return TerminalObservation(
                    task_id=task.id,
                    attempt=task.attempt_count,
                    result_category="terminal_failure",
                    observed_at=started_at,
                    failure_reason="learning_change_rejected_before_quality_assessment",
                )
            if learning_change.status != "proposed":
                raise TaskNotFinalizable(
                    "knowledge_quality_assessment_missing_for_decided_change"
                )
            return None
        learning_change = session.get(LearningChange, assessment.learning_change_id)
        if learning_change is None:
            raise TaskNotFinalizable("knowledge_quality_learning_change_missing")
        try:
            require_recorded_assessment(
                session,
                learning_change,
                require_task_done=task.status == "done",
            )
        except KnowledgeQualityAssessmentError as error:
            raise TaskNotFinalizable(str(error)) from error
        if (
            request.get("learning_change_id") != str(learning_change.id)
            or assessment.creating_task_id != task.id
        ):
            raise TaskNotFinalizable("knowledge_quality_assessment_request_mismatch")
        if task.status == "done":
            outcomes = list(
                session.scalars(
                    select(Outcome).where(
                        Outcome.recorded_by_task_id == task.id,
                        Outcome.outcome_type == "task_execution",
                    )
                )
            )
            if len(outcomes) != 1 or outcomes[0].observed_at is None:
                raise TaskNotFinalizable("knowledge_quality_task_outcome_missing")
            observed_at = outcomes[0].observed_at
        elif task.status == "running":
            observed_at = assessment.recorded_at
            if observed_at.tzinfo is None:
                raise TaskNotFinalizable(
                    "knowledge_quality_assessment_timestamp_invalid"
                )
        else:
            return None
        return TerminalObservation(
            task_id=task.id,
            attempt=task.attempt_count,
            result_category="success_knowledge_quality_assessed",
            observed_at=observed_at,
            knowledge_quality_assessment_id=assessment.id,
        )

    def _validate_update_thread_result(
        self,
        session: Session,
        task: Task,
        observation: TerminalObservation,
    ) -> None:
        """Validate RW-3 results against exact durable generation provenance."""
        if observation.result_category in {
            "terminal_failure",
            "success_update_thread_committed",
        }:
            if self._snapshot_store is None:
                raise TaskNotFinalizable(
                    "update_thread_snapshot_store_required"
                )
            from core.world_memory import (
                WorldMemoryError,
                validate_model_update_thread_terminal,
            )

            try:
                validate_model_update_thread_terminal(
                    session, task, observation, self._snapshot_store
                )
            except WorldMemoryError as error:
                raise TaskNotFinalizable(error.reason) from error
            return
        if observation.result_category != "success_no_change":
            raise TaskNotFinalizable("update_thread_result_category_invalid")

        from core.update_thread import (
            GENERATION_RECEIPT_EVENT_TYPE,
            PROPOSAL_FINGERPRINT_DOMAIN,
            PROPOSALS_EVENT_TYPE,
            TASK_TYPE,
            UPDATE_THREAD_ALLOWED_PROVIDERS,
            UpdateThreadTaskError,
            validate_update_thread_task_request,
        )
        from core.update_thread_context import (
            CONTEXT_EVENT_TYPE,
            AssembledUpdateThreadContext,
            UpdateThreadContextAssembler,
            UpdateThreadContextError,
        )

        try:
            request = validate_update_thread_task_request(session, task)
        except UpdateThreadTaskError as error:
            raise TaskNotFinalizable(error.reason) from error

        def current_attempt_event(event_type: str) -> Event:
            events = list(
                session.scalars(
                    select(Event).where(
                        Event.task_id == task.id,
                        Event.type == event_type,
                    )
                )
            )
            matching: list[Event] = []
            for event in events:
                if not isinstance(event.payload, dict):
                    raise TaskNotFinalizable(
                        "update_thread_result_event_corrupt"
                    )
                event_attempt = event.payload.get("attempt")
                if type(event_attempt) is not int:
                    raise TaskNotFinalizable(
                        "update_thread_result_event_corrupt"
                    )
                if event_attempt > task.attempt_count:
                    raise TaskNotFinalizable(
                        "update_thread_result_future_attempt"
                    )
                if event_attempt == task.attempt_count:
                    matching.append(event)
            if len(matching) != 1:
                raise TaskNotFinalizable(
                    "update_thread_result_event_missing_or_duplicate"
                )
            return matching[0]

        context_event = current_attempt_event(CONTEXT_EVENT_TYPE)
        context_payload = context_event.payload
        if (
            type(context_payload.get("schema_version")) is not int
            or context_payload.get("schema_version") != 1
            or context_payload.get("task_id") != str(task.id)
            or context_payload.get("team_id") != str(task.team_id)
            or context_payload.get("thread_id") != str(request.thread_id)
            or type(context_payload.get("policy_version")) is not int
            or context_payload.get("policy_version") != task.policy_version
            or not isinstance(context_payload.get("snapshot_ref"), str)
            or not isinstance(context_payload.get("content_hash"), str)
            or not isinstance(context_payload.get("manifest"), dict)
        ):
            raise TaskNotFinalizable("update_thread_context_event_invalid")
        if self._snapshot_store is None:
            raise TaskNotFinalizable("update_thread_snapshot_store_required")

        context = AssembledUpdateThreadContext(
            task_id=task.id,
            team_id=task.team_id,
            thread_id=request.thread_id,
            attempt=task.attempt_count,
            snapshot_ref=context_payload["snapshot_ref"],
            content_hash=context_payload["content_hash"],
            event_id=context_event.id,
            manifest=context_payload["manifest"],
            document={},
            replayed=True,
        )
        try:
            verified = UpdateThreadContextAssembler(
                self._session_factory, self._snapshot_store
            ).verify_context_in_session(session, task, context)
        except UpdateThreadContextError as error:
            raise TaskNotFinalizable(error.reason) from error

        receipt_event = current_attempt_event(GENERATION_RECEIPT_EVENT_TYPE)
        receipt = receipt_event.payload
        if (
            type(receipt.get("schema_version")) is not int
            or receipt.get("schema_version") != 1
            or receipt.get("task_id") != str(task.id)
            or receipt.get("team_id") != str(task.team_id)
            or receipt.get("thread_id") != str(request.thread_id)
            or type(receipt.get("attempt")) is not int
            or receipt.get("attempt") != task.attempt_count
            or type(receipt.get("policy_version")) is not int
            or receipt.get("policy_version") != task.policy_version
            or receipt.get("context_event_id") != str(verified.event_id)
            or receipt.get("context_snapshot_ref") != verified.snapshot_ref
            or receipt.get("context_content_hash") != verified.content_hash
            or receipt.get("actor_type") != "model_worker"
            or receipt.get("operation") != TASK_TYPE
            or receipt.get("provider") not in UPDATE_THREAD_ALLOWED_PROVIDERS
            or receipt.get("finish_reason") not in (None, "stop")
            or not isinstance(receipt.get("model"), str)
            or not receipt["model"]
            or not isinstance(receipt.get("raw_completion_text"), str)
            or not isinstance(receipt.get("charge_id"), str)
            or type(receipt.get("prompt_tokens")) is not int
            or type(receipt.get("completion_tokens")) is not int
        ):
            raise TaskNotFinalizable("update_thread_generation_receipt_invalid")

        def unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            result: dict[str, Any] = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate_json_object_key")
                result[key] = value
            return result

        try:
            raw_response = json.loads(
                receipt["raw_completion_text"],
                object_pairs_hook=unique_json_object,
            )
        except (TypeError, ValueError) as error:
            raise TaskNotFinalizable(
                "update_thread_no_change_receipt_output_invalid"
            ) from error
        if not isinstance(raw_response, dict) or set(raw_response) != {
            "proposals"
        } or raw_response["proposals"] != []:
            raise TaskNotFinalizable(
                "update_thread_no_change_receipt_output_invalid"
            )

        proposal_event = current_attempt_event(PROPOSALS_EVENT_TYPE)
        proposals = proposal_event.payload
        fingerprint = proposals.get("proposal_fingerprint")
        if (
            type(proposals.get("schema_version")) is not int
            or proposals.get("schema_version") != 1
            or proposals.get("task_id") != str(task.id)
            or proposals.get("team_id") != str(task.team_id)
            or proposals.get("thread_id") != str(request.thread_id)
            or type(proposals.get("attempt")) is not int
            or proposals.get("attempt") != task.attempt_count
            or type(proposals.get("policy_version")) is not int
            or proposals.get("policy_version") != task.policy_version
            or proposals.get("generation_receipt_event_id")
            != str(receipt_event.id)
            or proposals.get("context_event_id") != str(verified.event_id)
            or proposals.get("context_snapshot_ref") != verified.snapshot_ref
            or proposals.get("context_content_hash") != verified.content_hash
            or proposals.get("charge_id") != receipt["charge_id"]
            or proposals.get("proposals") != []
            or not isinstance(fingerprint, str)
            or len(fingerprint) != 71
            or not fingerprint.startswith("sha256:")
            or any(
                character not in "0123456789abcdef"
                for character in fingerprint[7:]
            )
        ):
            raise TaskNotFinalizable(
                "update_thread_no_change_proposal_event_invalid"
            )

        try:
            charge_id = UUID(receipt["charge_id"])
        except (TypeError, ValueError) as error:
            raise TaskNotFinalizable(
                "update_thread_generation_charge_invalid"
            ) from error
        charge = session.scalar(
            select(TaskGenerationCharge)
            .where(TaskGenerationCharge.id == charge_id)
            .with_for_update()
        )
        if (
            charge is None
            or charge.task_id != task.id
            or charge.attempt_count != task.attempt_count
            or charge.operation != TASK_TYPE
            or charge.provider != receipt["provider"]
            or charge.model != receipt["model"]
            or charge.request_id != receipt.get("request_id")
            or charge.input_tokens != receipt["prompt_tokens"]
            or charge.output_tokens != receipt["completion_tokens"]
            or charge.status != "reconciled"
            or charge.accounted_cost_usd is None
        ):
            raise TaskNotFinalizable(
                "update_thread_generation_charge_invalid"
            )

        fingerprint_basis = {
            "domain": PROPOSAL_FINGERPRINT_DOMAIN,
            "schema_version": 1,
            "task_id": str(task.id),
            "team_id": str(task.team_id),
            "thread_id": str(request.thread_id),
            "attempt": task.attempt_count,
            "policy_version": task.policy_version,
            "generation_receipt_event_id": str(receipt_event.id),
            "context_event_id": str(verified.event_id),
            "context_snapshot_ref": verified.snapshot_ref,
            "context_content_hash": verified.content_hash,
            "charge_id": str(charge.id),
            "proposals": [],
        }
        expected_fingerprint = "sha256:" + hashlib.sha256(
            _canonical_json(fingerprint_basis).encode("utf-8")
        ).hexdigest()
        if fingerprint != expected_fingerprint:
            raise TaskNotFinalizable(
                "update_thread_no_change_fingerprint_invalid"
            )

        if session.scalar(
            select(Event.id).where(
                Event.task_id == task.id,
                Event.type.in_(
                    (
                        "update_thread_committed",
                        "update_thread_rejected",
                        "update_thread_recovery_inconsistent",
                    )
                ),
            )
        ) is not None:
            raise TaskNotFinalizable(
                "update_thread_no_change_has_terminal_marker"
            )
        if session.scalar(
            select(EvidenceLink.id).where(
                EvidenceLink.originating_task_id == task.id
            )
        ) is not None:
            raise TaskNotFinalizable(
                "update_thread_no_change_has_evidence_write"
            )
        if session.scalar(
            select(ConfidenceChange.id).where(
                ConfidenceChange.created_by_task_id == task.id
            )
        ) is not None:
            raise TaskNotFinalizable(
                "update_thread_no_change_has_confidence_write"
            )
        from core.world_memory import WorldMemoryCommitService

        WorldMemoryCommitService._assert_model_empty_set_has_no_writes(
            session, task
        )

    @staticmethod
    def _validate_operator_update_task_request(
        session: Session, task: Task
    ) -> None:
        from core.world_memory import (
            WorldMemoryError,
            validate_operator_update_task_request,
        )

        try:
            validate_operator_update_task_request(
                session, task, require_thread_available=True
            )
        except WorldMemoryError as error:
            raise TaskNotEligible(error.reason) from error

    @staticmethod
    def _validate_operator_update_result(
        session: Session,
        task: Task,
        observation: TerminalObservation,
        *,
        allow_completed: bool = False,
    ) -> None:
        from core.world_memory import (
            WorldMemoryError,
            validate_operator_update_terminal,
        )

        try:
            validate_operator_update_terminal(
                session,
                task,
                observation,
                allow_completed=allow_completed,
            )
        except WorldMemoryError as error:
            raise TaskNotFinalizable(error.reason) from error

    @staticmethod
    def _record_interrupted_operator_update_failure(
        session: Session, task: Task, observed_at: datetime
    ) -> TerminalObservation:
        from core.world_memory import (
            WorldMemoryError,
            record_interrupted_operator_update_failure,
        )

        try:
            return record_interrupted_operator_update_failure(
                session, task, observed_at
            )
        except WorldMemoryError as error:
            raise TaskNotFinalizable(error.reason) from error

    @staticmethod
    def _committed_operator_update_observation(
        session: Session, task: Task
    ) -> TerminalObservation | None:
        from core.world_memory import (
            WorldMemoryError,
            committed_operator_update_observation,
        )

        try:
            return committed_operator_update_observation(session, task)
        except WorldMemoryError as error:
            raise TaskNotFinalizable(error.reason) from error

    def _committed_operator_decision_observation(
        self, session: Session, task: Task
    ) -> TerminalObservation | None:
        """Reconcile an Operator decision or a stale-target approval failure.

        A losing decision against an already-decided LearningChange fails
        deterministically. A proposal whose pinned target has since advanced
        also fails deterministically; both observations are reconstructed from
        durable request state and the current attempt's start Event.
        """
        if task.task_type != _OPERATOR_TASK_TYPE:
            return None
        if task.status == "failed":
            stale_failure = self._committed_operator_stale_failure_observation(
                session, task
            )
            if (
                stale_failure is not None
                and stale_failure.failure_reason
                in {
                    "knowledge_lifecycle_predecessor_reconstructed_history_"
                    "does_not_match_live_item",
                    "knowledge_lifecycle_successor_reconstructed_history_"
                    "does_not_match_live_item",
                }
            ):
                self._validate_operator_admission(
                    session,
                    task,
                    snapshot_store=self._snapshot_store,
                    session_factory=self._session_factory,
                    require_current=False,
                )
                return stale_failure
        stale_failure_reason: str | None = None
        try:
            self._validate_operator_admission(
                session,
                task,
                snapshot_store=self._snapshot_store,
                session_factory=self._session_factory,
            )
        except TaskNotEligible as error:
            if (
                str(error) not in _STALE_OPERATOR_APPROVAL_REASONS
                or task.status not in {"running", "failed"}
            ):
                raise TaskNotFinalizable(
                    "operator_task_request_event_invalid"
                ) from error
            stale_failure_reason = str(error)

        request_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == task.id,
                    Event.type == _OPERATOR_REQUEST_EVENT_TYPE,
                )
            )
        )
        if len(request_events) != 1 or not isinstance(
            request_events[0].payload, dict
        ):
            raise TaskNotFinalizable("operator_task_request_event_invalid")
        request_payload = request_events[0].payload
        try:
            learning_change_id = UUID(request_payload.get("learning_change_id"))
        except (TypeError, ValueError) as error:
            raise TaskNotFinalizable(
                "operator_task_request_target_invalid"
            ) from error

        learning_change = session.scalar(
            select(LearningChange)
            .where(
                LearningChange.id == learning_change_id,
                LearningChange.team_id == task.team_id,
            )
            .with_for_update()
        )
        if learning_change is None:
            raise TaskNotFinalizable("learning_change_not_found_for_task_team")

        decision_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == task.id,
                    Event.type.in_(_OPERATOR_DECISION_EVENT_TYPES),
                )
            )
        )
        if learning_change.status == "proposed":
            if (
                decision_events
                or learning_change.committed_by_task_id is not None
                or learning_change.operator_id is not None
                or learning_change.committed_at is not None
                or learning_change.committed_state is not None
            ):
                raise TaskNotFinalizable("learning_change_decision_state_mismatch")
            if stale_failure_reason is not None:
                started_at = self._current_attempt_start(session, task)
                if started_at is None:
                    raise TaskNotFinalizable("approval_task_start_event_invalid")
                return TerminalObservation(
                    task_id=task.id,
                    attempt=task.attempt_count,
                    result_category="terminal_failure",
                    observed_at=started_at,
                    failure_reason=stale_failure_reason,
                )
            return None
        if learning_change.status not in {"accepted", "rejected"}:
            raise TaskNotFinalizable("learning_change_decision_state_mismatch")
        if learning_change.committed_at is None:
            raise TaskNotFinalizable("learning_change_decision_timestamp_missing")

        result_category: Literal[
            "success_learning_change_accepted", "success_learning_change_rejected"
        ] = (
            "success_learning_change_accepted"
            if learning_change.status == "accepted"
            else "success_learning_change_rejected"
        )

        if learning_change.committed_by_task_id == task.id:
            observation = TerminalObservation(
                task_id=task.id,
                attempt=task.attempt_count,
                result_category=result_category,
                observed_at=learning_change.committed_at,
                learning_change_id=learning_change.id,
            )
            self._validate_learning_change_decision_result(
                session, task, observation
            )
            return observation

        # Another approval Task won. Its durable decision must itself be
        # internally valid before this Task is failed as the losing request.
        if decision_events or learning_change.committed_by_task_id is None:
            raise TaskNotFinalizable("learning_change_decision_owner_mismatch")
        winning_task = session.get(Task, learning_change.committed_by_task_id)
        if (
            winning_task is None
            or winning_task.team_id != task.team_id
            or winning_task.task_type != _OPERATOR_TASK_TYPE
            or winning_task.status not in {"running", "done"}
            or winning_task.attempt_count < 1
        ):
            raise TaskNotFinalizable("learning_change_decision_owner_invalid")

        winning_observation = TerminalObservation(
            task_id=winning_task.id,
            attempt=winning_task.attempt_count,
            result_category=result_category,
            observed_at=learning_change.committed_at,
            learning_change_id=learning_change.id,
        )
        self._validate_learning_change_decision_result(
            session,
            winning_task,
            winning_observation,
            allow_completed=winning_task.status == "done",
        )

        losing_started_at = TaskRuntime._current_attempt_start(session, task)
        if losing_started_at is None:
            raise TaskNotFinalizable("approval_task_start_event_invalid")
        return TerminalObservation(
            task_id=task.id,
            attempt=task.attempt_count,
            result_category="terminal_failure",
            observed_at=losing_started_at,
            failure_reason="learning_change_already_decided",
        )

    @staticmethod
    def _committed_operator_stale_failure_observation(
        session: Session, task: Task
    ) -> TerminalObservation | None:
        outcome = TaskRuntime._prior_terminal(session, task.id)
        if outcome is None:
            return None
        events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == task.id,
                    Event.type.in_(("task_attempt_failed", "task_failed")),
                    Event.payload["attempt_count"].as_integer()
                    == task.attempt_count,
                )
            )
        )
        by_type = {item.type: item for item in events}
        if len(events) != 2 or set(by_type) != {
            "task_attempt_failed",
            "task_failed",
        }:
            raise TaskNotFinalizable("operator_stale_failure_events_invalid")
        payload = by_type["task_failed"].payload
        if not isinstance(payload, dict):
            raise TaskNotFinalizable("operator_stale_failure_event_invalid")
        failure_reason = payload.get("failure_reason")
        if (
            not isinstance(failure_reason, str)
            or failure_reason not in _STALE_OPERATOR_APPROVAL_REASONS
        ):
            return None
        if (
            outcome.subject_kind != "task"
            or outcome.subject_id != task.id
            or outcome.recorded_by_task_id != task.id
            or outcome.outcome_type != "task_execution"
            or outcome.expected is not None
            or outcome.observation_snapshot_ref is None
            or outcome.observation_hash is None
            or outcome.observed_at is None
        ):
            raise TaskNotFinalizable("operator_stale_failure_outcome_invalid")
        for item in events:
            event_payload = item.payload
            if (
                not isinstance(event_payload, dict)
                or event_payload.get("from_status") != "running"
                or event_payload.get("to_status") != "failed"
                or event_payload.get("attempt_count") != task.attempt_count
                or event_payload.get("result_category") != "terminal_failure"
                or event_payload.get("failure_reason") != failure_reason
                or event_payload.get("outcome_id") != str(outcome.id)
                or event_payload.get("observation_snapshot_ref")
                != outcome.observation_snapshot_ref
                or event_payload.get("observation_hash") != outcome.observation_hash
            ):
                raise TaskNotFinalizable("operator_stale_failure_event_invalid")
        return TerminalObservation(
            task_id=task.id,
            attempt=task.attempt_count,
            result_category="terminal_failure",
            observed_at=outcome.observed_at,
            failure_reason=failure_reason,
        )

    @staticmethod
    def _is_r6g_evaluation_task(session: Session, task: Task) -> bool:
        """Identify a D9 evaluator Task, including a damaged request Event.

        The exact no-cost Task shape identifies an unenqueued/missing-request
        candidate; the Event identifies a request whose Task shape was altered.
        Generic EvaluationService component fixtures with their own budgets
        remain outside this automatic R6-G Task protocol.
        """
        if task.task_type != _EVALUATION_TASK_TYPE:
            return False
        request_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == task.id,
                    Event.type == _EVALUATION_REQUEST_EVENT_TYPE,
                )
            )
        )
        exact_shape = (
            task.objective_id is None
            and task.plan_id is None
            and task.plan_action_id is None
            and task.allowed_writes == _EVALUATION_ALLOWED_WRITES
            and task.budget == _R6G_EVALUATION_BUDGET
            and task.max_attempts == _EVALUATION_MAX_ATTEMPTS
        )
        return exact_shape or bool(request_events)

    @staticmethod
    def _is_knowledge_quality_task(session: Session, task: Task) -> bool:
        if task.task_type == _KNOWLEDGE_QUALITY_TASK_TYPE:
            return True
        return session.scalar(
            select(Event.id).where(
                Event.task_id == task.id,
                Event.type == _KNOWLEDGE_QUALITY_REQUEST_EVENT_TYPE,
            )
        ) is not None

    @staticmethod
    def _validate_knowledge_quality_task_request(
        session: Session,
        task: Task,
        *,
        require_proposed: bool = True,
    ) -> dict[str, Any]:
        from core.knowledge_quality import (
            KnowledgeQualityAssessmentError,
            validate_quality_task_request,
        )

        try:
            return validate_quality_task_request(
                session, task, require_proposed=require_proposed
            )
        except KnowledgeQualityAssessmentError as error:
            raise TaskNotFinalizable(error.reason) from error

    @staticmethod
    def _is_knowledge_lifecycle_task(session: Session, task: Task) -> bool:
        if task.task_type == _KNOWLEDGE_LIFECYCLE_TASK_TYPE:
            return True
        return session.scalar(
            select(Event.id).where(
                Event.task_id == task.id,
                Event.type == _KNOWLEDGE_LIFECYCLE_REQUEST_EVENT_TYPE,
            )
        ) is not None

    @staticmethod
    def _is_knowledge_revalidation_task(session: Session, task: Task) -> bool:
        if task.task_type == _KNOWLEDGE_REVALIDATION_TASK_TYPE:
            return True
        return session.scalar(
            select(Event.id).where(
                Event.task_id == task.id,
                Event.type == _KNOWLEDGE_REVALIDATION_REQUEST_EVENT_TYPE,
            )
        ) is not None

    @staticmethod
    def _validate_knowledge_revalidation_task_shell(
        session: Session, task: Task
    ) -> dict[str, Any]:
        """Validate the narrow Task and durable request envelope without evidence IO."""
        if (
            task.task_type != _KNOWLEDGE_REVALIDATION_TASK_TYPE
            or task.team_id is None
            or task.objective_id is not None
            or task.plan_id is not None
            or task.plan_action_id is not None
            or task.allowed_writes != _KNOWLEDGE_REVALIDATION_ALLOWED_WRITES
            or task.budget != _KNOWLEDGE_REVALIDATION_BUDGET
            or task.max_attempts != _KNOWLEDGE_REVALIDATION_MAX_ATTEMPTS
            or isinstance(task.attempt_count, bool)
            or not isinstance(task.attempt_count, int)
            or task.attempt_count < 0
            or task.attempt_count > task.max_attempts
            or (
                task.status in {"running", "done", "failed"}
                and task.attempt_count < 1
            )
            or (task.completed_at is not None and task.status != "done")
        ):
            raise TaskNotFinalizable(
                "knowledge_revalidation_task_shape_invalid"
            )
        from core.knowledge_revalidation import (
            REQUEST_EVENT_TYPE,
            _sha256_json,
        )

        events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == task.id,
                    Event.type == REQUEST_EVENT_TYPE,
                )
            )
        )
        if len(events) != 1 or not isinstance(events[0].payload, dict):
            raise TaskNotFinalizable(
                "knowledge_revalidation_request_event_invalid"
            )
        payload = events[0].payload
        expected_fields = {
            "schema_version",
            "task_type",
            "task_id",
            "team_id",
            "learning_change_id",
            "proposed_by_task_id",
            "knowledge_item_id",
            "current_learning_change_id",
            "target_content_version",
            "target_content_hash",
            "target_content_hash_scheme",
            "target_state_hash",
            "proposal_hash",
            "proposed_state_hash",
            "evidence_basis_hash",
            "policy_version",
            "idempotency_key",
            "request_hash",
        }
        if (
            set(payload) != expected_fields
            or payload.get("schema_version") != 1
            or payload.get("task_type") != _KNOWLEDGE_REVALIDATION_TASK_TYPE
            or payload.get("task_id") != str(task.id)
            or payload.get("team_id") != str(task.team_id)
            or not isinstance(payload.get("learning_change_id"), str)
            or not isinstance(payload.get("idempotency_key"), str)
        ):
            raise TaskNotFinalizable(
                "knowledge_revalidation_request_event_invalid"
            )
        unsigned = {
            key: value for key, value in payload.items() if key != "request_hash"
        }
        if payload.get("request_hash") != _sha256_json(unsigned):
            raise TaskNotFinalizable(
                "knowledge_revalidation_request_hash_mismatch"
            )
        return payload

    def _validate_knowledge_revalidation_task_request(
        self,
        session: Session,
        task: Task,
        *,
        require_proposed: bool = True,
        require_current: bool = True,
    ) -> Any:
        from core.knowledge_revalidation import (
            KnowledgeRevalidationAssessmentError,
            validate_revalidation_task_request,
        )

        if self._snapshot_store is None:
            raise TaskNotFinalizable(
                "knowledge_revalidation_snapshot_store_required"
            )
        self._validate_knowledge_revalidation_task_shell(session, task)
        try:
            return validate_revalidation_task_request(
                session,
                task,
                self._session_factory,
                self._snapshot_store,
                require_proposed=require_proposed,
                require_current=require_current,
            )
        except KnowledgeRevalidationAssessmentError as error:
            raise TaskNotFinalizable(error.reason) from error

    def _validate_knowledge_revalidation_result(
        self,
        session: Session,
        task: Task,
        observation: TerminalObservation,
        *,
        allow_completed: bool = False,
    ) -> None:
        from core.knowledge_revalidation import (
            KnowledgeRevalidationAssessmentError,
            require_recorded_assessment,
        )

        if (
            task.task_type != _KNOWLEDGE_REVALIDATION_TASK_TYPE
            or task.team_id is None
            or task.allowed_writes != _KNOWLEDGE_REVALIDATION_ALLOWED_WRITES
            or task.objective_id is not None
            or task.plan_id is not None
            or task.plan_action_id is not None
            or task.max_attempts != _KNOWLEDGE_REVALIDATION_MAX_ATTEMPTS
            or task.budget != _KNOWLEDGE_REVALIDATION_BUDGET
            or task.status != ("done" if allow_completed else "running")
            or task.attempt_count != observation.attempt
            or observation.knowledge_revalidation_assessment_id is None
            or self._snapshot_store is None
        ):
            raise TaskNotFinalizable(
                "knowledge_revalidation_result_task_shape_invalid"
            )
        assessment = session.scalar(
            select(KnowledgeRevalidationAssessment).where(
                KnowledgeRevalidationAssessment.id
                == observation.knowledge_revalidation_assessment_id,
                KnowledgeRevalidationAssessment.team_id == task.team_id,
                KnowledgeRevalidationAssessment.task_id == task.id,
            )
        )
        if assessment is None:
            raise TaskNotFinalizable(
                "knowledge_revalidation_assessment_not_recorded"
            )
        learning_change = session.scalar(
            select(LearningChange).where(
                LearningChange.id == assessment.learning_change_id,
                LearningChange.team_id == task.team_id,
            )
        )
        if learning_change is None:
            raise TaskNotFinalizable(
                "knowledge_revalidation_learning_change_missing"
            )
        try:
            verified = require_recorded_assessment(
                session,
                learning_change,
                self._snapshot_store,
                self._session_factory,
                require_task_done=allow_completed,
                require_current=not allow_completed,
            )
        except KnowledgeRevalidationAssessmentError as error:
            raise TaskNotFinalizable(error.reason) from error
        if verified.id != observation.knowledge_revalidation_assessment_id:
            raise TaskNotFinalizable(
                "knowledge_revalidation_assessment_binding_invalid"
            )
        if allow_completed:
            if task.completed_at != observation.observed_at:
                raise TaskNotFinalizable(
                    "knowledge_revalidation_terminal_timestamp_mismatch"
                )
        elif verified.recorded_at != observation.observed_at:
            raise TaskNotFinalizable(
                "knowledge_revalidation_terminal_timestamp_mismatch"
            )

    def _committed_knowledge_revalidation_assessment_observation(
        self, session: Session, task: Task
    ) -> TerminalObservation | None:
        from core.knowledge_revalidation import (
            KnowledgeRevalidationAssessmentError,
            require_recorded_assessment,
        )

        if not self._is_knowledge_revalidation_task(session, task):
            return None
        payload = self._validate_knowledge_revalidation_task_shell(session, task)
        try:
            learning_change_id = UUID(payload["learning_change_id"])
        except (TypeError, ValueError) as error:
            raise TaskNotFinalizable(
                "knowledge_revalidation_learning_change_id_invalid"
            ) from error
        learning_change = session.scalar(
            select(LearningChange).where(
                LearningChange.id == learning_change_id,
                LearningChange.team_id == task.team_id,
            )
        )
        if learning_change is None:
            raise TaskNotFinalizable(
                "knowledge_revalidation_learning_change_missing"
            )
        assessment = session.scalar(
            select(KnowledgeRevalidationAssessment).where(
                KnowledgeRevalidationAssessment.task_id == task.id,
                KnowledgeRevalidationAssessment.team_id == task.team_id,
            )
        )
        started_at = self._current_attempt_start(session, task)
        if started_at is None:
            raise TaskNotFinalizable(
                "knowledge_revalidation_task_start_event_invalid"
            )
        if assessment is None:
            if task.status == "done":
                raise TaskNotFinalizable(
                    "knowledge_revalidation_completed_assessment_missing"
                )
            if learning_change.status != "proposed":
                return TerminalObservation(
                    task_id=task.id,
                    attempt=task.attempt_count,
                    result_category="terminal_failure",
                    observed_at=started_at,
                    failure_reason=(
                        "knowledge_revalidation_learning_change_not_proposed"
                    ),
                )
            try:
                self._validate_knowledge_revalidation_task_request(
                    session,
                    task,
                    require_proposed=True,
                    require_current=True,
                )
            except TaskNotFinalizable as error:
                return TerminalObservation(
                    task_id=task.id,
                    attempt=task.attempt_count,
                    result_category="terminal_failure",
                    observed_at=started_at,
                    failure_reason=str(error),
                )
            return None

        if self._snapshot_store is None:
            raise TaskNotFinalizable(
                "knowledge_revalidation_snapshot_store_required"
            )
        try:
            verified = require_recorded_assessment(
                session,
                learning_change,
                self._snapshot_store,
                self._session_factory,
                require_task_done=task.status == "done",
                require_current=task.status == "running",
            )
        except KnowledgeRevalidationAssessmentError as error:
            if task.status == "done":
                raise TaskNotFinalizable(error.reason) from error
            return TerminalObservation(
                task_id=task.id,
                attempt=task.attempt_count,
                result_category="terminal_failure",
                observed_at=started_at,
                failure_reason=error.reason,
            )
        if verified.task_id != task.id:
            raise TaskNotFinalizable(
                "knowledge_revalidation_assessment_task_mismatch"
            )
        if task.status == "done":
            outcomes = list(
                session.scalars(
                    select(Outcome).where(
                        Outcome.recorded_by_task_id == task.id,
                        Outcome.outcome_type == "task_execution",
                    )
                )
            )
            if len(outcomes) != 1 or outcomes[0].observed_at is None:
                raise TaskNotFinalizable(
                    "knowledge_revalidation_task_outcome_missing"
                )
            observed_at = outcomes[0].observed_at
        else:
            observed_at = verified.recorded_at
        return TerminalObservation(
            task_id=task.id,
            attempt=task.attempt_count,
            result_category="success_knowledge_revalidation_assessed",
            observed_at=observed_at,
            knowledge_revalidation_assessment_id=verified.id,
        )

    @staticmethod
    def _is_knowledge_lifecycle_recording_corruption(reason: str) -> bool:
        """Distinguish immutable-record/Event corruption from stale proposals."""
        prefixes = (
            "knowledge_lifecycle_assessment_",
            "knowledge_lifecycle_recorded_",
            "knowledge_lifecycle_request_event_",
            "knowledge_lifecycle_request_binding_",
            "knowledge_lifecycle_task_start_event_",
        )
        exact = {
            "knowledge_lifecycle_task_shape_invalid",
            "knowledge_lifecycle_request_hash_mismatch",
            "knowledge_lifecycle_retire_variant_shape_invalid",
            "knowledge_lifecycle_successor_variant_shape_invalid",
            "knowledge_lifecycle_successor_binding_invalid",
            "knowledge_lifecycle_successor_content_hash_invalid",
            "knowledge_lifecycle_successor_state_hash_invalid",
            "knowledge_lifecycle_successor_review_after_invalid",
            "knowledge_lifecycle_task_request_mismatch",
        }
        return reason.startswith(prefixes) or reason in exact

    @staticmethod
    def _validate_knowledge_lifecycle_task_shell(
        session: Session, task: Task
    ) -> dict[str, Any]:
        """Validate the lifecycle Task envelope and its unique request Event."""
        if (
            task.task_type != _KNOWLEDGE_LIFECYCLE_TASK_TYPE
            or task.team_id is None
            or task.objective_id is not None
            or task.plan_id is not None
            or task.plan_action_id is not None
            or task.allowed_writes != _KNOWLEDGE_LIFECYCLE_ALLOWED_WRITES
            or task.budget != _KNOWLEDGE_LIFECYCLE_BUDGET
            or task.max_attempts != _KNOWLEDGE_LIFECYCLE_MAX_ATTEMPTS
            or isinstance(task.attempt_count, bool)
            or not isinstance(task.attempt_count, int)
            or task.attempt_count < 0
            or task.attempt_count > task.max_attempts
            or (
                task.status in {"running", "done", "failed"}
                and task.attempt_count < 1
            )
            or (task.completed_at is not None and task.status != "done")
        ):
            raise TaskNotFinalizable("knowledge_lifecycle_task_shape_invalid")
        from core.knowledge_lifecycle import REQUEST_EVENT_TYPE, _sha256_json

        events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == task.id,
                    Event.type == REQUEST_EVENT_TYPE,
                )
            )
        )
        if len(events) != 1 or not isinstance(events[0].payload, dict):
            raise TaskNotFinalizable("knowledge_lifecycle_request_event_invalid")
        payload = events[0].payload
        base_fields = {
            "schema_version",
            "task_type",
            "task_id",
            "team_id",
            "learning_change_id",
            "operation",
            "proposed_by_task_id",
            "knowledge_item_id",
            "current_learning_change_id",
            "target_content_version",
            "target_content_hash",
            "target_content_hash_scheme",
            "target_state_hash",
            "target_status",
            "proposal_hash",
            "proposed_state_hash",
            "evidence_basis_hash",
            "operator_issuer",
            "operator_subject",
            "operator_provenance_recorded_at",
            "policy_version",
            "idempotency_key",
            "request_hash",
        }
        successor_fields = {
            "successor_knowledge_item_id",
            "successor_team_id",
            "successor_current_learning_change_id",
            "successor_content_version",
            "successor_content_hash",
            "successor_content_hash_scheme",
            "successor_status",
            "successor_review_after",
            "successor_state_hash",
        }
        operation = payload.get("operation")
        expected_fields = base_fields | (
            successor_fields if operation == "supersede" else set()
        )
        if (
            not isinstance(operation, str)
            or operation not in {"retire", "supersede"}
            or set(payload) != expected_fields
            or payload.get("schema_version") != 1
            or payload.get("task_type") != _KNOWLEDGE_LIFECYCLE_TASK_TYPE
            or payload.get("task_id") != str(task.id)
            or payload.get("team_id") != str(task.team_id)
            or not isinstance(payload.get("learning_change_id"), str)
            or not isinstance(payload.get("idempotency_key"), str)
            or not isinstance(payload.get("request_hash"), str)
        ):
            raise TaskNotFinalizable("knowledge_lifecycle_request_event_invalid")
        unsigned = {
            key: value for key, value in payload.items() if key != "request_hash"
        }
        if payload["request_hash"] != _sha256_json(unsigned):
            raise TaskNotFinalizable("knowledge_lifecycle_request_hash_mismatch")
        return payload

    def _validate_knowledge_lifecycle_task_request(
        self,
        session: Session,
        task: Task,
        *,
        require_proposed: bool = True,
    ) -> Any:
        from core.knowledge_lifecycle import (
            KnowledgeLifecycleAssessmentError,
            validate_lifecycle_task_request,
        )

        if self._snapshot_store is None:
            raise TaskNotFinalizable(
                "knowledge_lifecycle_snapshot_store_required"
            )
        self._validate_knowledge_lifecycle_task_shell(session, task)
        try:
            return validate_lifecycle_task_request(
                session,
                task,
                self._session_factory,
                self._snapshot_store,
                require_proposed=require_proposed,
            )
        except KnowledgeLifecycleAssessmentError as error:
            raise TaskNotFinalizable(error.reason) from error

    def _validate_knowledge_lifecycle_result(
        self,
        session: Session,
        task: Task,
        observation: TerminalObservation,
        *,
        allow_completed: bool = False,
    ) -> None:
        from core.knowledge_lifecycle import (
            KnowledgeLifecycleAssessmentError,
            require_recorded_assessment,
        )

        if (
            task.task_type != _KNOWLEDGE_LIFECYCLE_TASK_TYPE
            or task.team_id is None
            or task.allowed_writes != _KNOWLEDGE_LIFECYCLE_ALLOWED_WRITES
            or task.objective_id is not None
            or task.plan_id is not None
            or task.plan_action_id is not None
            or task.max_attempts != _KNOWLEDGE_LIFECYCLE_MAX_ATTEMPTS
            or task.budget != _KNOWLEDGE_LIFECYCLE_BUDGET
            or task.status != ("done" if allow_completed else "running")
            or task.attempt_count != observation.attempt
            or observation.knowledge_lifecycle_assessment_id is None
            or self._snapshot_store is None
        ):
            raise TaskNotFinalizable(
                "knowledge_lifecycle_result_task_shape_invalid"
            )
        assessment = session.scalar(
            select(KnowledgeLifecycleAssessment).where(
                KnowledgeLifecycleAssessment.id
                == observation.knowledge_lifecycle_assessment_id,
                KnowledgeLifecycleAssessment.team_id == task.team_id,
                KnowledgeLifecycleAssessment.task_id == task.id,
            )
        )
        if assessment is None:
            raise TaskNotFinalizable(
                "knowledge_lifecycle_assessment_not_recorded"
            )
        learning_change = session.scalar(
            select(LearningChange).where(
                LearningChange.id == assessment.learning_change_id,
                LearningChange.team_id == task.team_id,
            )
        )
        if learning_change is None:
            raise TaskNotFinalizable(
                "knowledge_lifecycle_learning_change_missing"
            )
        try:
            verified = require_recorded_assessment(
                session,
                learning_change,
                self._snapshot_store,
                self._session_factory,
                require_task_done=allow_completed,
                require_current=not allow_completed,
            )
        except KnowledgeLifecycleAssessmentError as error:
            raise TaskNotFinalizable(error.reason) from error
        if verified.id != observation.knowledge_lifecycle_assessment_id:
            raise TaskNotFinalizable(
                "knowledge_lifecycle_assessment_binding_invalid"
            )
        if allow_completed:
            if task.completed_at != observation.observed_at:
                raise TaskNotFinalizable(
                    "knowledge_lifecycle_terminal_timestamp_mismatch"
                )
            outcomes = list(
                session.scalars(
                    select(Outcome).where(
                        Outcome.recorded_by_task_id == task.id,
                        Outcome.outcome_type == "task_execution",
                    )
                )
            )
            terminal_events = list(
                session.scalars(
                    select(Event).where(
                        Event.task_id == task.id,
                        Event.type.in_(_TERMINAL_EVENTS),
                    )
                )
            )
            if (
                len(outcomes) != 1
                or len(terminal_events) != 1
                or terminal_events[0].type != "task_completed"
                or outcomes[0].team_id != task.team_id
                or outcomes[0].subject_kind != "task"
                or outcomes[0].subject_id != task.id
                or outcomes[0].observed_at != observation.observed_at
                or outcomes[0].observation_snapshot_ref is None
                or outcomes[0].observation_hash is None
            ):
                raise TaskNotFinalizable(
                    "knowledge_lifecycle_terminal_state_corrupt"
                )
            expected_terminal_payload = {
                "from_status": "running",
                "to_status": "done",
                "attempt_count": observation.attempt,
                "result_category": "success_knowledge_lifecycle_assessed",
                "failure_reason": None,
                "outcome_id": str(outcomes[0].id),
                "observation_snapshot_ref": outcomes[0].observation_snapshot_ref,
                "observation_hash": outcomes[0].observation_hash,
                "knowledge_lifecycle_assessment_id": str(verified.id),
            }
            if (
                terminal_events[0].payload != expected_terminal_payload
                or terminal_events[0].created_at < observation.observed_at
            ):
                raise TaskNotFinalizable(
                    "knowledge_lifecycle_terminal_event_invalid"
                )
        else:
            if verified.recorded_at != observation.observed_at:
                raise TaskNotFinalizable(
                    "knowledge_lifecycle_terminal_timestamp_mismatch"
                )
            prior_outcomes = list(
                session.scalars(
                    select(Outcome).where(
                        Outcome.recorded_by_task_id == task.id,
                        Outcome.outcome_type == "task_execution",
                    )
                )
            )
            terminal_events = list(
                session.scalars(
                    select(Event).where(
                        Event.task_id == task.id,
                        Event.type.in_(_TERMINAL_EVENTS),
                    )
                )
            )
            if prior_outcomes or terminal_events:
                raise TaskNotFinalizable(
                    "knowledge_lifecycle_terminal_state_corrupt"
                )

    def _committed_knowledge_lifecycle_assessment_observation(
        self, session: Session, task: Task
    ) -> TerminalObservation | None:
        from core.knowledge_lifecycle import (
            RECORDED_EVENT_TYPE,
            KnowledgeLifecycleAssessmentError,
            require_recorded_assessment,
        )

        if not self._is_knowledge_lifecycle_task(session, task):
            return None
        payload = self._validate_knowledge_lifecycle_task_shell(session, task)
        try:
            learning_change_id = UUID(payload["learning_change_id"])
        except (TypeError, ValueError) as error:
            raise TaskNotFinalizable(
                "knowledge_lifecycle_learning_change_id_invalid"
            ) from error
        learning_change = session.scalar(
            select(LearningChange).where(
                LearningChange.id == learning_change_id,
                LearningChange.team_id == task.team_id,
            )
        )
        if learning_change is None:
            raise TaskNotFinalizable(
                "knowledge_lifecycle_learning_change_missing"
            )
        assessments = list(
            session.scalars(
                select(KnowledgeLifecycleAssessment).where(
                    KnowledgeLifecycleAssessment.task_id == task.id,
                    KnowledgeLifecycleAssessment.team_id == task.team_id,
                )
            )
        )
        recorded_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == task.id,
                    Event.type == RECORDED_EVENT_TYPE,
                )
            )
        )
        started_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == task.id,
                    Event.type == "task_started",
                    Event.payload["attempt_count"].as_integer()
                    == task.attempt_count,
                )
            )
        )
        if (
            len(started_events) != 1
            or started_events[0].payload
            != {
                "from_status": "pending",
                "to_status": "running",
                "attempt_count": task.attempt_count,
            }
        ):
            raise TaskNotFinalizable(
                "knowledge_lifecycle_task_start_event_invalid"
            )
        started_at = started_events[0].created_at
        prior_outcomes = list(
            session.scalars(
                select(Outcome).where(
                    Outcome.recorded_by_task_id == task.id,
                    Outcome.outcome_type == "task_execution",
                )
            )
        )
        terminal_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == task.id,
                    Event.type.in_(_TERMINAL_EVENTS),
                )
            )
        )
        if prior_outcomes or terminal_events:
            raise TaskNotFinalizable(
                "knowledge_lifecycle_terminal_state_corrupt"
            )
        if not assessments:
            if recorded_events:
                raise TaskNotFinalizable(
                    "knowledge_lifecycle_recorded_event_without_assessment"
                )
            if task.status == "done":
                raise TaskNotFinalizable(
                    "knowledge_lifecycle_completed_assessment_missing"
                )
            if learning_change.status != "proposed":
                return TerminalObservation(
                    task_id=task.id,
                    attempt=task.attempt_count,
                    result_category="terminal_failure",
                    observed_at=started_at,
                    failure_reason="knowledge_lifecycle_learning_change_not_proposed",
                )
            try:
                self._validate_knowledge_lifecycle_task_request(
                    session, task, require_proposed=True
                )
            except TaskNotFinalizable as error:
                return TerminalObservation(
                    task_id=task.id,
                    attempt=task.attempt_count,
                    result_category="terminal_failure",
                    observed_at=started_at,
                    failure_reason=str(error),
                )
            return None
        if len(assessments) != 1:
            raise TaskNotFinalizable(
                "knowledge_lifecycle_assessment_cardinality_corrupt"
            )
        if self._snapshot_store is None:
            raise TaskNotFinalizable(
                "knowledge_lifecycle_snapshot_store_required"
            )
        try:
            verified = require_recorded_assessment(
                session,
                learning_change,
                self._snapshot_store,
                self._session_factory,
                require_task_done=task.status == "done",
                require_current=task.status == "running",
            )
        except KnowledgeLifecycleAssessmentError as error:
            if (
                task.status == "done"
                or self._is_knowledge_lifecycle_recording_corruption(error.reason)
            ):
                raise TaskNotFinalizable(error.reason) from error
            return TerminalObservation(
                task_id=task.id,
                attempt=task.attempt_count,
                result_category="terminal_failure",
                observed_at=started_at,
                failure_reason=error.reason,
            )
        if verified.task_id != task.id:
            raise TaskNotFinalizable(
                "knowledge_lifecycle_assessment_task_mismatch"
            )
        if task.status == "done":
            outcomes = list(
                session.scalars(
                    select(Outcome).where(
                        Outcome.recorded_by_task_id == task.id,
                        Outcome.outcome_type == "task_execution",
                    )
                )
            )
            if len(outcomes) != 1 or outcomes[0].observed_at is None:
                raise TaskNotFinalizable(
                    "knowledge_lifecycle_task_outcome_missing"
                )
            observed_at = outcomes[0].observed_at
        else:
            observed_at = verified.recorded_at
        return TerminalObservation(
            task_id=task.id,
            attempt=task.attempt_count,
            result_category="success_knowledge_lifecycle_assessed",
            observed_at=observed_at,
            knowledge_lifecycle_assessment_id=verified.id,
        )

    def _create_knowledge_quality_task_request(
        self, session: Session,
        source_task: Task,
        learning_change: LearningChange,
    ) -> Task:
        from core.experience_distiller import (
            ExperienceDistiller,
            ExperienceDistillerError,
        )
        from core.knowledge_quality import (
            build_quality_task_request,
            validate_quality_task_request,
        )

        if self._snapshot_store is None:
            raise TaskNotFinalizable("knowledge_quality_snapshot_store_required")
        try:
            _, canonical_pack = ExperienceDistiller(
                self._session_factory, self._snapshot_store, provider=None
            ).validate_learning_change(session, learning_change)
        except ExperienceDistillerError as error:
            raise TaskNotFinalizable(error.reason) from error
        if canonical_pack.basis_hash != learning_change.evidence_basis_hash:
            raise TaskNotFinalizable("knowledge_quality_evidence_basis_stale")

        task_id, payload = build_quality_task_request(
            session, source_task, learning_change, require_proposed=True
        )
        existing = session.get(Task, task_id)
        if existing is not None:
            try:
                validate_quality_task_request(
                    session, existing, require_proposed=True
                )
            except Exception as error:
                raise TaskNotFinalizable(
                    "knowledge_quality_task_existing_request_corrupt"
                ) from error
            return existing

        return create_assess_knowledge_quality_task(
            session,
            task_id=task_id,
            team_id=source_task.team_id,
            policy_version=source_task.policy_version,
            event_payload=payload,
        )

    def _create_knowledge_revalidation_task_request(
        self,
        session: Session,
        source_task: Task,
        learning_change: LearningChange,
    ) -> Task:
        from core.knowledge_revalidation import (
            KnowledgeRevalidationAssessmentError,
            build_revalidation_task_request,
            validate_revalidation_task_request,
        )

        if self._snapshot_store is None:
            raise TaskNotFinalizable(
                "knowledge_revalidation_snapshot_store_required"
            )
        try:
            task_id, payload = build_revalidation_task_request(
                session,
                self._session_factory,
                self._snapshot_store,
                learning_change,
                require_current=True,
            )
            existing = session.get(Task, task_id)
            if existing is not None:
                validate_revalidation_task_request(
                    session,
                    existing,
                    self._session_factory,
                    self._snapshot_store,
                    require_proposed=True,
                    require_current=True,
                )
                return existing
        except KnowledgeRevalidationAssessmentError as error:
            raise TaskNotFinalizable(error.reason) from error

        return create_assess_knowledge_revalidation_task(
            session,
            task_id=task_id,
            team_id=source_task.team_id,
            policy_version=payload["policy_version"],
            event_payload=payload,
        )

    def _create_knowledge_lifecycle_task_request(
        self,
        session: Session,
        source_task: Task,
        learning_change: LearningChange,
    ) -> Task:
        from core.knowledge_lifecycle import (
            KnowledgeLifecycleAssessmentError,
            build_lifecycle_task_request,
            validate_lifecycle_task_request,
        )

        if self._snapshot_store is None:
            raise TaskNotFinalizable("knowledge_lifecycle_snapshot_store_required")
        try:
            task_id, payload = build_lifecycle_task_request(
                session,
                self._session_factory,
                self._snapshot_store,
                learning_change,
            )
            existing = session.get(Task, task_id)
            if existing is not None:
                validate_lifecycle_task_request(
                    session,
                    existing,
                    self._session_factory,
                    self._snapshot_store,
                    require_proposed=True,
                )
                return existing
        except KnowledgeLifecycleAssessmentError as error:
            raise TaskNotFinalizable(error.reason) from error

        return create_assess_knowledge_lifecycle_task(
            session,
            task_id=task_id,
            team_id=source_task.team_id,
            policy_version=payload["policy_version"],
            event_payload=payload,
        )

    @staticmethod
    def _source_action_for_evaluation(
        session: Session, source_task: Task
    ) -> PlanAction:
        if (
            source_task.task_type != "ingest_source"
            or source_task.plan_id is None
            or source_task.plan_action_id is None
            or source_task.allowed_writes != ["Signal"]
        ):
            raise TaskNotFinalizable("evaluation_source_task_shape_invalid")
        plan = session.get(Plan, source_task.plan_id)
        action = session.get(
            PlanAction, (source_task.plan_id, source_task.plan_action_id)
        )
        if (
            plan is None
            or plan.team_id != source_task.team_id
            or plan.objective_id != source_task.objective_id
            or action is None
            or not isinstance(action.action, dict)
            or action.action.get("id") != str(action.action_id)
            or action.action.get("task_type") != "ingest_source"
            or action.action.get("tools")
            or not isinstance(action.action.get("origin_url"), str)
            or not action.action.get("origin_url")
            or not isinstance(action.action.get("source_type"), str)
            or not action.action.get("source_type")
        ):
            raise TaskNotFinalizable("evaluation_source_plan_action_invalid")

        policy = session.scalar(
            select(TeamPolicy).where(
                TeamPolicy.team_id == source_task.team_id,
                TeamPolicy.version == source_task.policy_version,
            )
        )
        if policy is None or not isinstance(policy.rules, dict):
            raise TaskNotFinalizable("evaluation_source_policy_missing")
        configured_sources = policy.rules.get("sources")
        if not isinstance(configured_sources, list) or not any(
            isinstance(item, dict)
            and item.get("origin_url") == action.action.get("origin_url")
            and item.get("source_type") == action.action.get("source_type")
            for item in configured_sources
        ):
            raise TaskNotFinalizable("evaluation_source_not_policy_configured")
        return action

    @staticmethod
    def _evaluation_request_payload(
        source_task: Task, outcome: Outcome, result_category: str
    ) -> dict[str, Any]:
        if result_category not in _R6G_SOURCE_RESULTS:
            raise TaskNotFinalizable("evaluation_source_result_unsupported")
        if (
            outcome.team_id != source_task.team_id
            or outcome.outcome_type != "task_execution"
            or outcome.subject_kind != "task"
            or outcome.subject_id != source_task.id
            or outcome.recorded_by_task_id != source_task.id
            or outcome.observation_snapshot_ref is None
            or outcome.observation_hash is None
            or outcome.observed_at is None
        ):
            raise TaskNotFinalizable("evaluation_source_outcome_invalid")
        expected_status = "failed" if result_category == "terminal_failure" else "done"
        if source_task.status != expected_status or source_task.attempt_count < 1:
            raise TaskNotFinalizable("evaluation_source_terminal_state_invalid")

        payload: dict[str, Any] = {
            "schema_version": 1,
            "operation": "evaluate_outcome",
            "team_id": str(source_task.team_id),
            "source_task_id": str(source_task.id),
            "source_attempt": source_task.attempt_count,
            "source_result_category": result_category,
            "source_plan_id": str(source_task.plan_id),
            "source_plan_action_id": str(source_task.plan_action_id),
            "policy_version": source_task.policy_version,
            "outcome_id": str(outcome.id),
            "observation_snapshot_ref": outcome.observation_snapshot_ref,
            "observation_hash": outcome.observation_hash,
            "evaluator_kind": _R6G_EVALUATOR_KIND,
            "evaluator_identity": _R6G_EVALUATOR_IDENTITY,
            "evaluator_revision": _R6G_EVALUATOR_REVISION,
        }
        payload["request_fingerprint"] = (
            "sha256:"
            + hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
        )
        return payload

    @staticmethod
    def _evaluation_task_id(payload: dict[str, Any]) -> UUID:
        return uuid5(
            _R6G_EVALUATION_NAMESPACE,
            "|".join(
                (
                    payload["team_id"],
                    payload["outcome_id"],
                    payload["evaluator_identity"],
                    payload["evaluator_revision"],
                )
            ),
        )

    @staticmethod
    def _validate_evaluation_task_request(
        session: Session, task: Task
    ) -> dict[str, Any]:
        if (
            task.task_type != _EVALUATION_TASK_TYPE
            or task.objective_id is not None
            or task.plan_id is not None
            or task.plan_action_id is not None
            or task.allowed_writes != _EVALUATION_ALLOWED_WRITES
            or task.budget != _R6G_EVALUATION_BUDGET
            or task.max_attempts != _EVALUATION_MAX_ATTEMPTS
            or task.status not in {"pending", "running", "done", "failed"}
            or task.attempt_count < 0
            or task.attempt_count > task.max_attempts
        ):
            raise TaskNotFinalizable("evaluation_task_shape_invalid")
        request_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == task.id,
                    Event.type == _EVALUATION_REQUEST_EVENT_TYPE,
                )
            )
        )
        if len(request_events) != 1 or not isinstance(
            request_events[0].payload, dict
        ):
            raise TaskNotFinalizable("evaluation_task_request_event_invalid")
        payload = request_events[0].payload
        expected_keys = {
            "schema_version",
            "operation",
            "team_id",
            "source_task_id",
            "source_attempt",
            "source_result_category",
            "source_plan_id",
            "source_plan_action_id",
            "policy_version",
            "outcome_id",
            "observation_snapshot_ref",
            "observation_hash",
            "evaluator_kind",
            "evaluator_identity",
            "evaluator_revision",
            "request_fingerprint",
        }
        if set(payload) != expected_keys:
            raise TaskNotFinalizable("evaluation_task_request_payload_invalid")
        fingerprint_fields = {
            key: value for key, value in payload.items()
            if key != "request_fingerprint"
        }
        expected_fingerprint = (
            "sha256:"
            + hashlib.sha256(
                _canonical_json(fingerprint_fields).encode("utf-8")
            ).hexdigest()
        )
        if payload.get("request_fingerprint") != expected_fingerprint:
            raise TaskNotFinalizable("evaluation_task_request_fingerprint_invalid")
        if (
            payload.get("schema_version") != 1
            or payload.get("operation") != _EVALUATION_TASK_TYPE
            or payload.get("evaluator_kind") != _R6G_EVALUATOR_KIND
            or payload.get("evaluator_identity") != _R6G_EVALUATOR_IDENTITY
            or payload.get("evaluator_revision") != _R6G_EVALUATOR_REVISION
            or payload.get("team_id") != str(task.team_id)
            or payload.get("policy_version") != task.policy_version
            or isinstance(payload.get("source_attempt"), bool)
            or not isinstance(payload.get("source_attempt"), int)
            or payload["source_attempt"] < 1
            or isinstance(payload.get("policy_version"), bool)
            or not isinstance(payload.get("policy_version"), int)
        ):
            raise TaskNotFinalizable("evaluation_task_request_binding_invalid")
        try:
            source_task_id = UUID(payload["source_task_id"])
            outcome_id = UUID(payload["outcome_id"])
            source_plan_id = UUID(payload["source_plan_id"])
            source_action_id = UUID(payload["source_plan_action_id"])
        except (TypeError, ValueError) as error:
            raise TaskNotFinalizable(
                "evaluation_task_request_reference_invalid"
            ) from error

        source_task = session.get(Task, source_task_id)
        outcome = session.get(Outcome, outcome_id)
        if (
            source_task is None
            or outcome is None
            or source_task.team_id != task.team_id
            or source_task.status
            != (
                "failed"
                if payload["source_result_category"] == "terminal_failure"
                else "done"
            )
            or source_task.attempt_count != payload["source_attempt"]
            or source_task.plan_id != source_plan_id
            or source_task.plan_action_id != source_action_id
            or source_task.policy_version != task.policy_version
        ):
            raise TaskNotFinalizable("evaluation_task_source_binding_invalid")
        TaskRuntime._source_action_for_evaluation(session, source_task)
        expected_payload = TaskRuntime._evaluation_request_payload(
            source_task, outcome, payload["source_result_category"]
        )
        if payload != expected_payload:
            raise TaskNotFinalizable("evaluation_task_request_mismatch")
        expected_task_id = TaskRuntime._evaluation_task_id(expected_payload)
        if task.id != expected_task_id:
            raise TaskNotFinalizable("evaluation_task_id_mismatch")
        source_terminal_types = (
            ("task_attempt_failed", "task_failed")
            if expected_payload["source_result_category"] == "terminal_failure"
            else ("task_completed",)
        )
        for event_type in source_terminal_types:
            matching = [
                event for event in session.scalars(
                    select(Event).where(
                        Event.task_id == source_task.id,
                        Event.type == event_type,
                    )
                )
                if event.payload.get("attempt_count") == source_task.attempt_count
            ]
            if len(matching) != 1:
                raise TaskNotFinalizable("evaluation_source_terminal_event_invalid")
            event_payload = matching[0].payload
            expected_status = (
                "failed"
                if expected_payload["source_result_category"] == "terminal_failure"
                else "done"
            )
            if (
                event_payload.get("from_status") != "running"
                or event_payload.get("to_status") != expected_status
                or event_payload.get("attempt_count") != source_task.attempt_count
                or event_payload.get("result_category")
                != expected_payload["source_result_category"]
                or event_payload.get("outcome_id") != str(outcome.id)
                or event_payload.get("observation_snapshot_ref")
                != outcome.observation_snapshot_ref
                or event_payload.get("observation_hash") != outcome.observation_hash
            ):
                raise TaskNotFinalizable("evaluation_source_terminal_event_mismatch")
        if (
            task.attempt_count == 0 and task.status != "pending"
        ) or (
            task.status == "done" and task.completed_at is None
        ) or (
            task.status == "failed" and task.completed_at is not None
        ):
            raise TaskNotFinalizable("evaluation_task_lifecycle_state_invalid")
        return payload

    def _create_evaluation_task_request(
        self,
        session: Session,
        source_task: Task,
        outcome: Outcome,
        result_category: str,
    ) -> UUID:
        self._source_action_for_evaluation(session, source_task)
        payload = self._evaluation_request_payload(
            source_task, outcome, result_category
        )
        task_id = self._evaluation_task_id(payload)
        if session.get(Task, task_id) is not None:
            raise TaskNotFinalizable("evaluation_task_id_conflict")
        evaluation_task = create_evaluate_outcome_task(
            session,
            task_id=task_id,
            team_id=source_task.team_id,
            policy_version=source_task.policy_version,
            event_payload=payload,
        )
        self._validate_evaluation_task_request(session, evaluation_task)
        return evaluation_task.id

    def _verify_terminal_evaluation_request(
        self,
        session: Session,
        source_task: Task,
        outcome: Outcome,
        observation: TerminalObservation,
    ) -> None:
        if source_task.task_type != "ingest_source" or source_task.plan_id is None:
            return
        expected_payload = self._evaluation_request_payload(
            source_task, outcome, observation.result_category
        )
        evaluation_task = session.get(
            Task, self._evaluation_task_id(expected_payload)
        )
        if evaluation_task is None:
            raise TaskNotFinalizable("evaluation_task_request_missing")
        validated_payload = self._validate_evaluation_task_request(
            session, evaluation_task
        )
        if validated_payload != expected_payload:
            raise TaskNotFinalizable("evaluation_task_request_mismatch")

    def _committed_evaluation_observation(
        self, session: Session, task: Task
    ) -> TerminalObservation | None:
        request = self._validate_evaluation_task_request(session, task)
        evaluations = list(
            session.scalars(
                select(Evaluation).where(Evaluation.created_by_task_id == task.id)
            )
        )
        related_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == task.id,
                    Event.type.in_(
                        (
                            "evaluation_proposed",
                            "evaluation_recorded",
                            "evaluation_rejected",
                        )
                    ),
                )
            )
        )
        if not evaluations:
            if related_events:
                raise TaskNotFinalizable("evaluation_task_history_corrupt")
            return None
        if len(evaluations) != 1:
            raise TaskNotFinalizable("evaluation_task_history_conflict")
        evaluation = evaluations[0]
        if (
            evaluation.team_id != task.team_id
            or evaluation.outcome_id != UUID(request["outcome_id"])
            or evaluation.created_by_task_id != task.id
            or evaluation.evaluator_kind != _R6G_EVALUATOR_KIND
            or evaluation.evaluator_identity != _R6G_EVALUATOR_IDENTITY
            or evaluation.evaluator_revision != _R6G_EVALUATOR_REVISION
            or evaluation.idempotency_key
            != self._r6g_evaluation_idempotency_key(request["request_fingerprint"])
        ):
            raise TaskNotFinalizable("evaluation_task_result_binding_invalid")

        links = list(
            session.scalars(
                select(EvidenceLink)
                .where(
                    EvidenceLink.subject_kind == "evaluation",
                    EvidenceLink.subject_id == evaluation.id,
                    EvidenceLink.team_id == task.team_id,
                )
                .order_by(EvidenceLink.reference_key)
            )
        )
        if not links:
            raise TaskNotFinalizable("evaluation_task_evidence_missing")
        from core.evaluations import EvaluationService, _sha256_json

        if self._snapshot_store is None:
            raise TaskNotFinalizable("snapshot_store_not_configured")
        evaluation_service = EvaluationService(
            self._session_factory, self._snapshot_store
        )
        team = session.get(Team, task.team_id)
        if team is None:
            raise TaskNotFinalizable("evaluation_task_team_missing")
        normalized_links: list[dict[str, Any]] = []
        for link in links:
            try:
                evaluation_service._revalidate_link(session, team, link)
            except (AttributeError, ValueError) as error:
                raise TaskNotFinalizable("evaluation_task_evidence_invalid") from error
            normalized_links.append(EvaluationService._link_payload(link))
        if not any(
            link["source_kind"] == "outcome"
            and link["outcome_id"] == str(evaluation.outcome_id)
            for link in normalized_links
        ):
            raise TaskNotFinalizable("evaluation_task_primary_outcome_missing")
        proposal_payload = {
            "team_id": str(task.team_id),
            "outcome_id": str(evaluation.outcome_id),
            "conclusion": evaluation.conclusion,
            "findings": evaluation.findings,
            "evidence": normalized_links,
            "evaluator_kind": evaluation.evaluator_kind,
            "evaluator_identity": evaluation.evaluator_identity,
            "evaluator_revision": evaluation.evaluator_revision,
            "idempotency_key": evaluation.idempotency_key,
        }
        if _sha256_json(proposal_payload) != evaluation.proposal_hash:
            raise TaskNotFinalizable("evaluation_task_proposal_hash_mismatch")

        proposed_events = [
            event
            for event in related_events
            if event.type == "evaluation_proposed"
        ]
        if (
            len(proposed_events) != 1
            or proposed_events[0].payload
            != {
                "evaluation_id": str(evaluation.id),
                "outcome_id": str(evaluation.outcome_id),
                "proposal_hash": evaluation.proposal_hash,
                "evaluator_kind": evaluation.evaluator_kind,
            }
        ):
            raise TaskNotFinalizable("evaluation_task_proposal_event_invalid")

        started_at = self._current_attempt_start(session, task)
        if started_at is None:
            raise TaskNotFinalizable("evaluation_task_start_event_missing")
        if evaluation.status == "proposed":
            if (
                evaluation.resolved_by_task_id is not None
                or evaluation.resolved_at is not None
                or evaluation.rejection_reason is not None
                or len(related_events) != 1
            ):
                raise TaskNotFinalizable(
                    "evaluation_task_proposal_disposition_mismatch"
                )
            return None
        if evaluation.resolved_by_task_id != task.id or evaluation.resolved_at is None:
            raise TaskNotFinalizable("evaluation_task_disposition_owner_invalid")
        if evaluation.status == "recorded":
            disposition_events = [
                event
                for event in related_events
                if event.type == "evaluation_recorded"
            ]
            expected_event = {
                "evaluation_id": str(evaluation.id),
                "outcome_id": str(evaluation.outcome_id),
                "proposal_hash": evaluation.proposal_hash,
            }
            result_category: Literal[
                "success_evaluation_recorded", "success_evaluation_rejected"
            ] = "success_evaluation_recorded"
        elif evaluation.status == "rejected":
            rejection_reason = evaluation.rejection_reason
            if not isinstance(rejection_reason, str) or not rejection_reason:
                raise TaskNotFinalizable(
                    "evaluation_rejection_reason_missing"
                )
            disposition_events = [
                event
                for event in related_events
                if event.type == "evaluation_rejected"
            ]
            expected_event = {
                "evaluation_id": str(evaluation.id),
                "outcome_id": str(evaluation.outcome_id),
                "reason": rejection_reason,
            }
            result_category = "success_evaluation_rejected"
        else:
            raise TaskNotFinalizable("evaluation_task_disposition_invalid")
        if (
            len(disposition_events) != 1
            or disposition_events[0].payload != expected_event
            or len(related_events) != 2
        ):
            raise TaskNotFinalizable("evaluation_task_disposition_event_invalid")
        return TerminalObservation(
            task_id=task.id,
            attempt=task.attempt_count,
            result_category=result_category,
            observed_at=started_at,
            evaluation_id=evaluation.id,
        )

    @staticmethod
    def _r6g_evaluation_idempotency_key(request_fingerprint: str) -> str:
        return "r6g-evaluate-v1:" + request_fingerprint.removeprefix("sha256:")

    @staticmethod
    def _current_attempt_start(session: Session, task: Task) -> datetime | None:
        """The latest `task_started` Event for the Task's current attempt.

        `attempt_count` counts successful admissions, so the current attempt's
        start is the newest `task_started` Event carrying that attempt number.
        """
        return session.scalar(
            select(func.max(Event.created_at)).where(
                Event.task_id == task.id,
                Event.type == "task_started",
                Event.payload["attempt_count"].as_integer() == task.attempt_count,
            )
        )

    @staticmethod
    def _validate_control_task_result(
        session: Session,
        task: Task,
        observation: TerminalObservation,
        *,
        allow_completed: bool = False,
    ) -> None:
        """Validate service-protocol results before TaskRuntime terminalization."""
        if task.status != "running" and not (
            allow_completed and task.status == "done"
        ):
            raise TaskNotFinalizable("task_not_running")
        if task.attempt_count != observation.attempt:
            raise TaskNotFinalizable("stale_attempt")

        if observation.result_category in _STRATEGY_SUCCESS_CATEGORIES:
            if task.task_type != "propose_strategy":
                raise TaskNotFinalizable("strategy_result_wrong_task_type")
            if task.allowed_writes != []:
                raise TaskNotFinalizable("strategy_result_write_scope_violation")
            if task.objective_id is None or any(
                value is not None
                for value in (observation.plan_id, observation.plan_event_id)
            ):
                raise TaskNotFinalizable("strategy_result_scope_invalid")
            events = list(
                session.scalars(
                    select(Event).where(
                        Event.task_id == task.id,
                        Event.type.in_(
                            ("strategy_proposal_accepted", "strategy_proposal_rejected")
                        ),
                    )
                )
            )
            expected_type = (
                "strategy_proposal_accepted"
                if observation.result_category == "success_strategy_accepted"
                else "strategy_proposal_rejected"
            )
            if (
                len(events) != 1
                or events[0].id != observation.strategy_event_id
                or events[0].type != expected_type
                or not isinstance(events[0].payload, dict)
            ):
                raise TaskNotFinalizable("strategy_disposition_event_invalid")
            payload = events[0].payload
            reason = payload.get("reason")
            proposal_json = payload.get("proposal_json")
            proposal_hash = payload.get("proposal_hash")
            assessment = payload.get("assessment")
            provenance = payload.get("context_provenance")
            if (
                payload.get("operation") != "propose_strategy"
                or payload.get("team_id") != str(task.team_id)
                or payload.get("objective_id") != str(task.objective_id)
                or payload.get("policy_version") != task.policy_version
                or (
                    expected_type == "strategy_proposal_accepted"
                    and reason is not None
                )
                or (
                    expected_type == "strategy_proposal_rejected"
                    and (not isinstance(reason, str) or not reason.strip())
                )
                or not isinstance(proposal_json, str)
                or not isinstance(proposal_hash, str)
                or hashlib.sha256(proposal_json.encode("utf-8")).hexdigest()
                != proposal_hash
                or not isinstance(assessment, dict)
                or not isinstance(assessment.get("basis"), dict)
                or not isinstance(assessment["basis"].get("sha256"), str)
                or (
                    provenance is not None
                    and (
                        not isinstance(provenance, dict)
                        or set(provenance)
                        != {"event_id", "snapshot_ref", "content_hash"}
                    )
                )
            ):
                raise TaskNotFinalizable("strategy_disposition_payload_invalid")
            charge_reference = payload.get("generation_charge_id")
            if provenance is None and charge_reference is None:
                if session.scalar(
                    select(Event.id).where(
                        Event.task_id == task.id,
                        Event.type == "context_assembled",
                    )
                ) is not None:
                    raise TaskNotFinalizable(
                        "strategy_disposition_provenance_mismatch"
                    )
            else:
                if not isinstance(provenance, dict) or set(provenance) != {
                    "event_id", "snapshot_ref", "content_hash"
                }:
                    raise TaskNotFinalizable(
                        "strategy_disposition_provenance_invalid"
                    )
                try:
                    context_event_id = UUID(provenance["event_id"])
                    charge_id = UUID(charge_reference)
                except (KeyError, TypeError, ValueError) as error:
                    raise TaskNotFinalizable(
                        "strategy_disposition_provenance_invalid"
                    ) from error
                context_event = session.get(Event, context_event_id)
                charge = session.get(TaskGenerationCharge, charge_id)
                if (
                    context_event is None
                    or context_event.task_id != task.id
                    or context_event.type != "context_assembled"
                    or context_event.payload.get("snapshot_ref")
                    != provenance["snapshot_ref"]
                    or context_event.payload.get("content_hash")
                    != provenance["content_hash"]
                    or charge is None
                    or charge.task_id != task.id
                    or charge.operation != "strategy_proposal"
                    or charge.status != "reconciled"
                    or charge.accounted_cost_usd is None
                    or charge.input_tokens is None
                    or charge.output_tokens is None
                    or charge.attempt_count > task.attempt_count
                ):
                    raise TaskNotFinalizable(
                        "strategy_disposition_provenance_mismatch"
                    )
            if session.scalar(
                select(Plan.id).where(Plan.created_by_task_id == task.id)
            ) is not None:
                raise TaskNotFinalizable("strategy_task_materialized_plan")
            return

        if observation.result_category == "success_plan_created":
            if (
                task.task_type != "create_plan"
                or task.allowed_writes != ["Plan"]
                or task.objective_id is None
                or observation.plan_id is None
                or observation.plan_event_id is None
                or observation.strategy_event_id is not None
            ):
                raise TaskNotFinalizable("plan_result_scope_invalid")
            plan = session.get(Plan, observation.plan_id)
            if (
                plan is None
                or plan.created_by_task_id != task.id
                or plan.team_id != task.team_id
                or plan.objective_id != task.objective_id
            ):
                raise TaskNotFinalizable("plan_result_not_created_by_task")
            created_events = list(
                session.scalars(
                    select(Event).where(
                        Event.task_id == task.id,
                        Event.type == "plan_created",
                    )
                )
            )
            if (
                len(created_events) != 1
                or created_events[0].id != observation.plan_event_id
                or created_events[0].payload.get("plan_id") != str(plan.id)
            ):
                raise TaskNotFinalizable("plan_created_event_invalid")
            # Reuse the service's complete reconstruction validator: accepted
            # Strategy provenance, immutable actions, materialized Tasks,
            # Plan lifecycle and the exact plan_created payload are all checked.
            from core.plans import PlanService

            try:
                reconstructed = PlanService._reconstruct(session, plan.id)
            except ValueError as error:
                raise TaskNotFinalizable(
                    "plan_creation_records_corrupt"
                ) from error
            if (
                reconstructed.event_id != observation.plan_event_id
                or reconstructed.plan_id != observation.plan_id
            ):
                raise TaskNotFinalizable("plan_created_reconstruction_mismatch")
            return

        raise TaskNotFinalizable("control_task_result_unsupported")

    def _committed_control_task_observation(
        self, session: Session, task: Task
    ) -> TerminalObservation | None:
        """Reconstruct a committed Strategy/Plan service result for recovery."""
        started_at = self._current_attempt_start(session, task)
        if started_at is None:
            raise TaskNotFinalizable("control_task_start_event_missing")
        if task.task_type == "propose_strategy":
            events = list(
                session.scalars(
                    select(Event).where(
                        Event.task_id == task.id,
                        Event.type.in_(
                            ("strategy_proposal_accepted", "strategy_proposal_rejected")
                        ),
                    )
                )
            )
            if not events:
                return None
            if len(events) != 1:
                raise TaskNotFinalizable("strategy_disposition_event_conflict")
            event = events[0]
            observation = TerminalObservation(
                task_id=task.id,
                attempt=task.attempt_count,
                result_category=(
                    "success_strategy_accepted"
                    if event.type == "strategy_proposal_accepted"
                    else "success_strategy_rejected"
                ),
                observed_at=started_at,
                strategy_event_id=event.id,
            )
            self._validate_control_task_result(session, task, observation)
            return observation

        if task.task_type == "create_plan":
            created = list(
                session.scalars(
                    select(Event).where(
                        Event.task_id == task.id,
                        Event.type == "plan_created",
                    )
                )
            )
            rejected = list(
                session.scalars(
                    select(Event).where(
                        Event.task_id == task.id,
                        Event.type == "plan_creation_rejected",
                    )
                )
            )
            if created and rejected:
                raise TaskNotFinalizable("plan_creation_disposition_conflict")
            if created:
                if len(created) != 1 or not isinstance(created[0].payload, dict):
                    raise TaskNotFinalizable("plan_created_event_conflict")
                try:
                    plan_id = UUID(created[0].payload["plan_id"])
                except (KeyError, TypeError, ValueError) as error:
                    raise TaskNotFinalizable("plan_created_event_invalid") from error
                observation = TerminalObservation(
                    task_id=task.id,
                    attempt=task.attempt_count,
                    result_category="success_plan_created",
                    observed_at=started_at,
                    plan_id=plan_id,
                    plan_event_id=created[0].id,
                )
                self._validate_control_task_result(session, task, observation)
                return observation
            if rejected:
                if len(rejected) != 1 or not isinstance(rejected[0].payload, dict):
                    raise TaskNotFinalizable("plan_rejection_event_conflict")
                payload = rejected[0].payload
                reason = payload.get("reason")
                if (
                    payload.get("operation") != "create_plan"
                    or payload.get("team_id") != str(task.team_id)
                    or payload.get("objective_id") != str(task.objective_id)
                    or payload.get("accepted_event_id") is None
                    or payload.get("proposal_hash") is None
                    or not isinstance(reason, str)
                    or not reason.strip()
                ):
                    raise TaskNotFinalizable("plan_rejection_event_invalid")
                return TerminalObservation(
                    task_id=task.id,
                    attempt=task.attempt_count,
                    result_category="terminal_failure",
                    observed_at=started_at,
                    failure_reason=reason,
                )
            if session.scalar(
                select(Plan.id).where(Plan.created_by_task_id == task.id)
            ) is not None:
                raise TaskNotFinalizable("plan_creation_event_missing")
            return None

        return None

    @staticmethod
    def _validate_evaluation_result(session: Session, task: Task,
        observation: TerminalObservation) -> None:
        if task.task_type != "evaluate_outcome":
            raise TaskNotFinalizable("evaluation_result_wrong_task_type")
        if TaskRuntime._is_r6g_evaluation_task(session, task):
            TaskRuntime._validate_evaluation_task_request(session, task)
        if not {"Evaluation", "EvidenceLink"}.issubset(set(task.allowed_writes)):
            raise TaskNotFinalizable("evaluation_result_write_scope_missing")
        expected_status = "recorded" if observation.result_category == "success_evaluation_recorded" else "rejected"  # noqa: E501
        evaluation = session.scalar(select(Evaluation).where(
            Evaluation.id == observation.evaluation_id,
                Evaluation.team_id == task.team_id
        ))
        if (evaluation is None or evaluation.created_by_task_id != task.id
            or evaluation.resolved_by_task_id != task.id or evaluation.status != expected_status):  # noqa: E501
            raise TaskNotFinalizable("evaluation_not_recorded")

    @staticmethod
    def _validate_knowledge_quality_result(
        session: Session,
        task: Task,
        observation: TerminalObservation,
        *,
        allow_completed: bool = False,
    ) -> None:
        from core.knowledge_quality import (
            KnowledgeQualityAssessmentError,
            require_recorded_assessment,
        )

        if (
            task.task_type != _KNOWLEDGE_QUALITY_TASK_TYPE
            or task.team_id is None
            or task.allowed_writes != _KNOWLEDGE_QUALITY_ALLOWED_WRITES
            or task.objective_id is not None
            or task.plan_id is not None
            or task.plan_action_id is not None
            or task.max_attempts != _KNOWLEDGE_QUALITY_MAX_ATTEMPTS
            or task.budget != _KNOWLEDGE_QUALITY_BUDGET
            or task.status != ("done" if allow_completed else "running")
            or task.attempt_count != observation.attempt
            or observation.knowledge_quality_assessment_id is None
        ):
            raise TaskNotFinalizable("knowledge_quality_result_task_shape_invalid")
        assessment = session.scalar(
            select(KnowledgeQualityAssessment).where(
                KnowledgeQualityAssessment.id
                == observation.knowledge_quality_assessment_id,
                KnowledgeQualityAssessment.team_id == task.team_id,
                KnowledgeQualityAssessment.creating_task_id == task.id,
            )
        )
        if assessment is None:
            raise TaskNotFinalizable("knowledge_quality_assessment_not_recorded")
        learning_change = session.get(LearningChange, assessment.learning_change_id)
        if learning_change is None or learning_change.team_id != task.team_id:
            raise TaskNotFinalizable("knowledge_quality_learning_change_missing")
        try:
            require_recorded_assessment(
                session,
                learning_change,
                require_task_done=allow_completed,
            )
        except KnowledgeQualityAssessmentError as error:
            raise TaskNotFinalizable(str(error)) from error
        if allow_completed and task.completed_at != observation.observed_at:
            raise TaskNotFinalizable("knowledge_quality_terminal_timestamp_mismatch")

    def _validate_learning_change_decision_result(
        self,
        session: Session,
        task: Task,
        observation: TerminalObservation,
        *,
        allow_completed: bool = False,
    ) -> None:
        """Validate a committed Operator decision before Task terminalization."""
        if task.task_type != _OPERATOR_TASK_TYPE:
            raise TaskNotFinalizable(
                "learning_change_decision_result_wrong_task_type"
            )
        if task.status != "running" and not (
            allow_completed and task.status == "done"
        ):
            raise TaskNotFinalizable("task_not_running")
        if task.attempt_count != observation.attempt:
            raise TaskNotFinalizable("stale_attempt")
        if task.allowed_writes != _OPERATOR_ALLOWED_WRITES:
            raise TaskNotFinalizable(
                "learning_change_decision_write_scope_violation"
            )
        if allow_completed and task.completed_at != observation.observed_at:
            raise TaskNotFinalizable("recorded_terminal_outcome_corrupt")

        try:
            self._validate_operator_admission(
                session,
                task,
                allow_completed=allow_completed,
                snapshot_store=self._snapshot_store,
                session_factory=self._session_factory,
                require_current=False,
            )
        except TaskNotEligible as error:
            raise TaskNotFinalizable(
                "operator_task_request_event_invalid"
            ) from error

        request_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == task.id,
                    Event.type == _OPERATOR_REQUEST_EVENT_TYPE,
                )
            )
        )
        if len(request_events) != 1 or not isinstance(
            request_events[0].payload, dict
        ):
            raise TaskNotFinalizable("operator_task_request_event_invalid")
        request_payload = request_events[0].payload

        requested_decision = request_payload.get("decision")
        expected_decision = (
            "accept"
            if observation.result_category == "success_learning_change_accepted"
            else "reject"
        )
        if requested_decision != expected_decision:
            raise TaskNotFinalizable("learning_change_decision_result_mismatch")
        quality_assessment_id_value = request_payload.get(
            "knowledge_quality_assessment_id"
        )
        quality_assessment_hash = request_payload.get(
            "knowledge_quality_assessment_hash"
        )
        if expected_decision == "reject" and (
            quality_assessment_id_value is not None
            or quality_assessment_hash is not None
        ):
            raise TaskNotFinalizable("operator_quality_assessment_reference_invalid")
        learning_change_id_value = request_payload.get("learning_change_id")
        try:
            learning_change_id = UUID(learning_change_id_value)
        except (TypeError, ValueError) as error:
            raise TaskNotFinalizable(
                "operator_task_request_target_invalid"
            ) from error
        if (
            str(learning_change_id) != learning_change_id_value
            or observation.learning_change_id != learning_change_id
        ):
            raise TaskNotFinalizable("learning_change_decision_target_mismatch")

        learning_change = session.scalar(
            select(LearningChange)
            .where(
                LearningChange.id == learning_change_id,
                LearningChange.team_id == task.team_id,
            )
            .with_for_update()
        )
        expected_status = "accepted" if expected_decision == "accept" else "rejected"
        if learning_change is None or learning_change.team_id != task.team_id:
            raise TaskNotFinalizable("learning_change_not_found_for_task_team")
        if expected_decision == "accept":
            if learning_change.operation == "revalidate":
                from core.knowledge_revalidation import (
                    KnowledgeRevalidationAssessmentError,
                )
                from core.knowledge_revalidation import (
                    require_recorded_assessment as require_revalidation_assessment,
                )

                if self._snapshot_store is None:
                    raise TaskNotFinalizable(
                        "operator_revalidation_snapshot_context_missing"
                    )
                try:
                    revalidation_assessment = require_revalidation_assessment(
                        session,
                        learning_change,
                        self._snapshot_store,
                        self._session_factory,
                        require_task_done=True,
                        require_current=False,
                    )
                except KnowledgeRevalidationAssessmentError as error:
                    raise TaskNotFinalizable(str(error)) from error
                approval_binding = request_payload.get("approval_binding")
                if (
                    quality_assessment_id_value is not None
                    or quality_assessment_hash is not None
                    or not isinstance(approval_binding, dict)
                    or approval_binding.get("assessment_type")
                    != "knowledge_revalidation"
                    or approval_binding.get("assessment_id")
                    != str(revalidation_assessment.id)
                    or approval_binding.get("assessment_payload_hash")
                    != revalidation_assessment.payload_hash
                ):
                    raise TaskNotFinalizable(
                        "operator_revalidation_assessment_binding_invalid"
                    )
            elif learning_change.operation in {"retire", "supersede"}:
                from core.knowledge_lifecycle import (
                    KnowledgeLifecycleAssessmentError,
                )
                from core.knowledge_lifecycle import (
                    require_recorded_assessment as require_lifecycle_assessment,
                )

                if self._snapshot_store is None:
                    raise TaskNotFinalizable(
                        "operator_lifecycle_snapshot_context_missing"
                    )
                try:
                    lifecycle_assessment = require_lifecycle_assessment(
                        session,
                        learning_change,
                        self._snapshot_store,
                        self._session_factory,
                        require_task_done=True,
                        require_current=False,
                    )
                except KnowledgeLifecycleAssessmentError as error:
                    raise TaskNotFinalizable(str(error)) from error
                approval_binding = request_payload.get("approval_binding")
                if (
                    quality_assessment_id_value is not None
                    or quality_assessment_hash is not None
                    or not isinstance(approval_binding, dict)
                    or approval_binding.get("assessment_type")
                    != "knowledge_lifecycle"
                    or approval_binding.get("assessment_id")
                    != str(lifecycle_assessment.id)
                    or approval_binding.get("assessment_payload_hash")
                    != lifecycle_assessment.payload_hash
                ):
                    raise TaskNotFinalizable(
                        "operator_lifecycle_assessment_binding_invalid"
                    )
            else:
                from core.knowledge_quality import (
                    KnowledgeQualityAssessmentError,
                    require_recorded_assessment,
                )

                if (
                    not isinstance(quality_assessment_id_value, str)
                    or not isinstance(quality_assessment_hash, str)
                ):
                    raise TaskNotFinalizable("operator_quality_assessment_required")
                try:
                    quality_assessment_id = UUID(quality_assessment_id_value)
                except ValueError as error:
                    raise TaskNotFinalizable(
                        "operator_quality_assessment_reference_invalid"
                    ) from error
                if str(quality_assessment_id) != quality_assessment_id_value:
                    raise TaskNotFinalizable(
                        "operator_quality_assessment_reference_invalid"
                    )
                try:
                    quality_assessment = require_recorded_assessment(
                        session, learning_change, require_task_done=True
                    )
                except KnowledgeQualityAssessmentError as error:
                    raise TaskNotFinalizable(str(error)) from error
                if (
                    str(quality_assessment.id) != quality_assessment_id_value
                    or quality_assessment.assessment_payload_hash
                    != quality_assessment_hash
                ):
                    raise TaskNotFinalizable(
                        "operator_quality_assessment_binding_invalid"
                    )
        if (
            learning_change is None
            or learning_change.status != expected_status
            or learning_change.committed_by_task_id != task.id
            or learning_change.operator_id != request_payload.get("operator_id")
            or learning_change.decision_reason != request_payload.get(
                "rejection_reason"
            )
            or learning_change.target_kind != "knowledge_item"
            or (
                learning_change.operation == "create"
                and (
                    learning_change.previous_state is not None
                    or learning_change.target_id is not None
                )
            )
            or (
                learning_change.operation
                in {"revise", "revalidate", "retire", "supersede"}
                and (
                    learning_change.previous_state is None
                    or learning_change.target_id is None
                )
            )
            or learning_change.operation
            not in {"create", "revise", "revalidate", "retire", "supersede"}
            or not isinstance(learning_change.proposed_state, dict)
            or learning_change.committed_at is None
            or learning_change.committed_at != observation.observed_at
        ):
            raise TaskNotFinalizable("learning_change_decision_state_mismatch")

        evidence_basis_hash = learning_change.evidence_basis_hash
        proposal_hash = learning_change.proposed_state.get("proposal_hash")
        for value in (evidence_basis_hash, proposal_hash):
            if (
                not isinstance(value, str)
                or len(value) != 71
                or not value.startswith("sha256:")
                or any(character not in "0123456789abcdef" for character in value[7:])
            ):
                raise TaskNotFinalizable("learning_change_decision_hash_invalid")

        decision_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == task.id,
                    Event.type.in_(_OPERATOR_DECISION_EVENT_TYPES),
                )
            )
        )
        expected_event_type = (
            "learning_change_accepted"
            if expected_decision == "accept"
            else "learning_change_rejected"
        )
        if len(decision_events) != 1:
            raise TaskNotFinalizable("learning_change_decision_event_invalid")
        decision_event = decision_events[0]
        event_payload = decision_event.payload
        if not isinstance(event_payload, dict):
            raise TaskNotFinalizable("learning_change_decision_event_invalid")

        decision_attempt = event_payload.get("attempt_count")
        if (
            isinstance(decision_attempt, bool)
            or not isinstance(decision_attempt, int)
            or decision_attempt < 1
            or decision_attempt > task.attempt_count
        ):
            raise TaskNotFinalizable("learning_change_decision_event_mismatch")

        decision_start_event: Event | None = None
        for started_attempt in {decision_attempt, observation.attempt}:
            start_events = list(
                session.scalars(
                    select(Event).where(
                        Event.task_id == task.id,
                        Event.type == "task_started",
                        Event.payload["attempt_count"].as_integer()
                        == started_attempt,
                    )
                )
            )
            if (
                len(start_events) != 1
                or start_events[0].payload
                != {
                    "from_status": "pending",
                    "to_status": "running",
                    "attempt_count": started_attempt,
                }
            ):
                raise TaskNotFinalizable("approval_task_start_event_invalid")
            if started_attempt == decision_attempt:
                decision_start_event = start_events[0]

        expected_payload: dict[str, Any] = {
            "schema_version": 1,
            "learning_change_id": str(learning_change.id),
            "operation": learning_change.operation,
            "decision": expected_decision,
            "operator_id": request_payload["operator_id"],
            "approval_task_id": str(task.id),
            "attempt_count": decision_attempt,
            "evidence_basis_hash": evidence_basis_hash,
            "proposal_hash": proposal_hash,
            "committed_at": learning_change.committed_at.isoformat(),
        }
        if request_payload.get("schema_version") == 3:
            expected_payload["schema_version"] = 2
            expected_payload["request_fingerprint"] = request_payload[
                "request_fingerprint"
            ]
            expected_payload["approval_binding"] = request_payload[
                "approval_binding"
            ]

        if expected_decision == "accept":
            if learning_change.operation == "revalidate":
                approval_binding = request_payload.get("approval_binding")
                if not isinstance(approval_binding, dict):
                    raise TaskNotFinalizable("operator_approval_binding_invalid")
                expected_payload["knowledge_revalidation_assessment_id"] = (
                    approval_binding.get("assessment_id")
                )
                expected_payload["knowledge_revalidation_assessment_hash"] = (
                    approval_binding.get("assessment_payload_hash")
                )
            elif learning_change.operation in {"retire", "supersede"}:
                approval_binding = request_payload.get("approval_binding")
                if not isinstance(approval_binding, dict):
                    raise TaskNotFinalizable("operator_approval_binding_invalid")
                expected_payload["knowledge_lifecycle_assessment_id"] = (
                    approval_binding.get("assessment_id")
                )
                expected_payload["knowledge_lifecycle_assessment_hash"] = (
                    approval_binding.get("assessment_payload_hash")
                )
                if learning_change.operation == "supersede":
                    expected_payload["successor_knowledge_item_id"] = (
                        learning_change.proposed_state["successor_knowledge_item_id"]
                    )
            else:
                expected_payload["knowledge_quality_assessment_id"] = (
                    quality_assessment_id_value
                )
                expected_payload["knowledge_quality_assessment_hash"] = (
                    quality_assessment_hash
                )
            committed_state: dict[str, Any] | None = None
            if learning_change.operation == "create":
                items = list(
                    session.scalars(
                        select(KnowledgeItem).where(
                            KnowledgeItem.origin_learning_change_id
                            == learning_change.id
                        )
                    )
                )
                if len(items) != 1:
                    raise TaskNotFinalizable(
                        "committed_knowledge_item_missing_or_duplicate"
                    )
                item = items[0]
                expected_version = 1
            else:
                items = list(
                    session.scalars(
                        select(KnowledgeItem).where(
                            KnowledgeItem.id == learning_change.target_id,
                            KnowledgeItem.team_id == learning_change.team_id,
                        )
                    )
                )
                if len(items) != 1:
                    raise TaskNotFinalizable(
                        "revised_knowledge_item_missing_or_duplicate"
                    )
                item = items[0]
                try:
                    committed_state, _ = decode_state_snapshot(
                        learning_change.committed_state,
                        learning_change_id=learning_change.id,
                        operation=learning_change.operation,
                    )
                except (KnowledgeHistoryError, TypeError, ValueError) as error:
                    raise TaskNotFinalizable(
                        "revised_knowledge_item_committed_snapshot_invalid"
                    ) from error
                expected_version = committed_state["version"]
            expected_payload["knowledge_item_id"] = str(item.id)
            expected_payload["knowledge_item_version"] = expected_version
            try:
                history = reconstruct_knowledge_item_history(session, item)
            except KnowledgeHistoryError as error:
                raise TaskNotFinalizable(str(error)) from error
            expected_supersedes_id = (
                learning_change.previous_state.get("state", {}).get(
                    "supersedes_item_id"
                )
                if learning_change.operation in {"retire", "supersede"}
                and isinstance(learning_change.previous_state, dict)
                else learning_change.proposed_state.get("supersedes_item_id")
            )
            root_state = history.states[0]
            successor_link_valid = (
                root_state["supersedes_item_id"] == expected_supersedes_id
            )
            if expected_supersedes_id is not None:
                try:
                    root_review_after = root_state["review_after"]
                    successor_link_valid = successor_link_valid and (
                        isinstance(root_review_after, str)
                        and datetime.fromisoformat(
                            root_review_after.replace("Z", "+00:00")
                        ) > learning_change.committed_at
                    )
                except (TypeError, ValueError):
                    successor_link_valid = False
            if learning_change.operation == "supersede":
                try:
                    successor_id = UUID(
                        learning_change.proposed_state["successor_knowledge_item_id"]
                    )
                    successor = session.get(KnowledgeItem, successor_id)
                    if (
                        successor is None
                        or successor.team_id != task.team_id
                        or successor.supersedes_item_id != item.id
                        or item.superseded_by_id != successor.id
                    ):
                        raise TaskNotFinalizable(
                            "committed_supersede_reciprocal_link_invalid"
                        )
                    reconstruct_knowledge_item_history(session, successor)
                except (
                    KeyError,
                    TypeError,
                    ValueError,
                    KnowledgeHistoryError,
                ) as error:
                    raise TaskNotFinalizable(
                        "committed_supersede_candidate_history_invalid"
                    ) from error
            if (
                learning_change.decision_reason is not None
                or item.team_id != task.team_id
                or not successor_link_valid
                or learning_change.id not in history.learning_change_ids
                or (
                    learning_change.operation == "create"
                    and history.learning_change_ids[0] != learning_change.id
                )
                or (
                    learning_change.operation
                in {"revise", "revalidate", "retire", "supersede"}
                    and (
                        committed_state is None
                        or history.states[
                            history.learning_change_ids.index(learning_change.id)
                        ] != committed_state
                    )
                )
            ):
                raise TaskNotFinalizable("committed_knowledge_item_mismatch")
        else:
            expected_payload["reason"] = request_payload.get("rejection_reason")
            if learning_change.committed_state is not None:
                raise TaskNotFinalizable(
                    "rejected_learning_change_has_committed_state"
                )
            if learning_change.operation == "create":
                existing_item = session.scalar(
                    select(KnowledgeItem.id).where(
                        KnowledgeItem.origin_learning_change_id
                        == learning_change.id
                    )
                )
                if existing_item is not None:
                    raise TaskNotFinalizable(
                        "rejected_learning_change_has_knowledge_item"
                    )
            else:
                rejected_target = session.get(
                    KnowledgeItem, learning_change.target_id
                )
                if (
                    rejected_target is None
                    or rejected_target.team_id != learning_change.team_id
                ):
                    raise TaskNotFinalizable("rejected_revision_target_missing")
                try:
                    history = reconstruct_knowledge_item_history(
                        session, rejected_target
                    )
                except KnowledgeHistoryError as error:
                    raise TaskNotFinalizable(str(error)) from error
                if learning_change.id in history.learning_change_ids:
                    raise TaskNotFinalizable(
                        "rejected_revision_appears_in_accepted_history"
                    )
            if (
                not isinstance(request_payload.get("rejection_reason"), str)
                or not request_payload["rejection_reason"]
            ):
                raise TaskNotFinalizable(
                    "rejected_learning_change_has_knowledge_item"
                )

        if (
            decision_event.type != expected_event_type
            or event_payload != expected_payload
            or decision_event.created_at != learning_change.committed_at
            or decision_start_event is None
            or decision_event.created_at < decision_start_event.created_at
        ):
            raise TaskNotFinalizable("learning_change_decision_event_mismatch")

    @staticmethod
    def _knowledge_item_state(item: KnowledgeItem) -> dict[str, Any]:
        """Return the canonical KnowledgeItem state shared with history validation."""
        return knowledge_item_state(item)

    @staticmethod
    def _validate_learning_change_result(
        session: Session, task: Task, observation: TerminalObservation
    ) -> None:
        if task.task_type != "propose_learning_change":
            raise TaskNotFinalizable("learning_change_result_wrong_task_type")
        if task.allowed_writes != ["LearningChange"]:
            raise TaskNotFinalizable("learning_change_result_write_scope_violation")
        learning_change = session.scalar(
            select(LearningChange).where(
                LearningChange.id == observation.learning_change_id,
                LearningChange.team_id == task.team_id,
            )
        )
        if (
            learning_change is None
            or not isinstance(learning_change.proposed_state, dict)
            or learning_change.proposed_by_task_id != task.id
            or learning_change.status != "proposed"
            or learning_change.target_kind != "knowledge_item"
            or learning_change.operation not in {
                "create", "revise", "revalidate", "retire", "supersede"
            }
            or learning_change.evidence_basis_hash
            != learning_change.proposed_state.get("evidence_basis_hash")
            or not isinstance(learning_change.evidence_basis, list)
            or not 1 <= len(learning_change.evidence_basis) <= 8
            or (
                learning_change.operation not in {"retire", "supersede"}
                and learning_change.proposed_state.get("evidence_case_count")
                != len(learning_change.evidence_basis)
            )
        ):
            raise TaskNotFinalizable("learning_change_not_proposed")

        proposal_state = learning_change.proposed_state
        proposal_hash = proposal_state.get("proposal_hash")
        if (
            not isinstance(proposal_hash, str)
            or not proposal_hash.startswith("sha256:")
            or len(proposal_hash) != 71
        ):
            raise TaskNotFinalizable("learning_change_proposal_hash_invalid")

        target_binding: dict[str, Any] | None = None
        supersedes_target_binding: dict[str, Any] | None = None
        successor_binding: dict[str, Any] | None = None
        if learning_change.operation == "create":
            if (
                learning_change.target_id is not None
                or learning_change.previous_state is not None
            ):
                raise TaskNotFinalizable("learning_change_create_shape_invalid")
            has_successor = (
                "supersedes_item_id" in proposal_state
                or "supersedes_target_binding" in proposal_state
            )
            if has_successor:
                from core.evaluations import _sha256_json as _proposal_sha256_json
                from core.experience_distiller import DistilledExperienceDraft

                expected_keys = set(DistilledExperienceDraft.model_fields) | {
                    "evidence_basis_hash",
                    "evidence_case_count",
                    "proposal_hash",
                    "supersedes_item_id",
                    "supersedes_target_binding",
                }
                raw_predecessor_id = proposal_state.get("supersedes_item_id")
                raw_binding = proposal_state.get("supersedes_target_binding")
                binding_keys = {
                    "target_knowledge_item_id",
                    "target_current_learning_change_id",
                    "target_content_version",
                    "target_content_hash",
                    "target_content_hash_scheme",
                    "target_state_hash",
                }
                try:
                    predecessor_id = UUID(raw_predecessor_id)
                except (TypeError, ValueError) as error:
                    raise TaskNotFinalizable(
                        "learning_change_successor_binding_invalid"
                    ) from error
                if (
                    set(proposal_state) != expected_keys
                    or not isinstance(raw_predecessor_id, str)
                    or str(predecessor_id) != raw_predecessor_id
                    or not isinstance(raw_binding, dict)
                    or set(raw_binding) != binding_keys
                ):
                    raise TaskNotFinalizable(
                        "learning_change_successor_binding_invalid"
                    )
                supersedes_target_binding = raw_binding
                draft_payload = {
                    key: proposal_state[key]
                    for key in DistilledExperienceDraft.model_fields
                }
                expected_proposal_hash = _proposal_sha256_json(
                    {
                        "draft": draft_payload,
                        "supersedes_item_id": raw_predecessor_id,
                        "supersedes_target_binding": raw_binding,
                    }
                )
                expected_idempotency_key = "r7b-create-successor-v1:" + (
                    _proposal_sha256_json(
                        {
                            "team_id": str(learning_change.team_id),
                            "task_id": str(task.id),
                            "evidence_basis_hash": learning_change.evidence_basis_hash,
                            "proposal_hash": expected_proposal_hash,
                            "supersedes_item_id": raw_predecessor_id,
                            "supersedes_target_binding": raw_binding,
                        }
                    ).removeprefix("sha256:")
                )
                if (
                    expected_proposal_hash != proposal_hash
                    or learning_change.idempotency_key != expected_idempotency_key
                ):
                    raise TaskNotFinalizable(
                        "learning_change_successor_proposal_binding_invalid"
                    )
        elif learning_change.operation == "revise":
            if (
                learning_change.target_id is None
                or not isinstance(learning_change.previous_state, dict)
                or not isinstance(proposal_state, dict)
            ):
                raise TaskNotFinalizable("learning_change_revise_shape_invalid")
            try:
                previous_raw_state = learning_change.previous_state.get("state")
                if not isinstance(previous_raw_state, dict):
                    raise KnowledgeHistoryError("snapshot_state_invalid")
                pointer = UUID(previous_raw_state.get("current_learning_change_id"))
                previous_state, reconstructed = decode_state_snapshot(
                    learning_change.previous_state,
                    learning_change_id=pointer,
                    operation="revise",
                    allow_legacy_root=False,
                )
                target = session.scalar(
                    select(KnowledgeItem)
                    .where(
                        KnowledgeItem.id == learning_change.target_id,
                        KnowledgeItem.team_id == learning_change.team_id,
                    )
                    .with_for_update()
                )
                if target is None or reconstructed:
                    raise KnowledgeHistoryError("revision_target_missing_or_legacy")
                live_state = knowledge_item_state(target)
                content_hash = knowledge_item_content_hash(target)
                if (
                    previous_state["id"] != str(target.id)
                    or previous_state["team_id"] != str(target.team_id)
                    or previous_state["status"] not in {"active", "needs_review"}
                    or target.status not in {"active", "needs_review"}
                    or live_state != previous_state
                    or target.version != previous_state["version"]
                    or target.current_learning_change_id != pointer
                ):
                    raise KnowledgeHistoryError("revision_target_stale")
                reconstruct_knowledge_item_history(session, target)
                target_binding = {
                    "target_knowledge_item_id": str(target.id),
                    "target_current_learning_change_id": previous_state[
                        "current_learning_change_id"
                    ],
                    "target_content_version": previous_state["version"],
                    "target_content_hash": content_hash,
                    "target_content_hash_scheme": (
                        "watch.r7b.knowledge-content.v2"
                    ),
                    "target_state_hash": learning_change.previous_state[
                        "snapshot_hash"
                    ],
                }
                expected_draft_fields = {
                    "kind",
                    "title",
                    "statement",
                    "body",
                    "applicability",
                    "preconditions",
                    "assumptions",
                    "limitations",
                    "non_applicability",
                    "failure_modes",
                    "known_counterexamples",
                    "missing_information",
                    "uncertainty",
                    "confidence",
                    "confidence_band",
                    "supporting_evidence_refs",
                    "contrary_evidence_refs",
                    "context_evidence_refs",
                }
                expected_state_keys = expected_draft_fields | {
                    "evidence_basis_hash",
                    "evidence_case_count",
                    "proposal_hash",
                }
                if set(proposal_state) != expected_state_keys:
                    raise KnowledgeHistoryError("revision_proposal_shape_invalid")
                draft_payload = {
                    key: proposal_state[key] for key in expected_draft_fields
                }
                from core.evaluations import _sha256_json as _proposal_sha256_json

                if _proposal_sha256_json(draft_payload) != proposal_hash:
                    raise KnowledgeHistoryError("revision_proposal_hash_mismatch")
                expected_idempotency_key = "r7b-revise-v1:" + _proposal_sha256_json(
                    {
                        "team_id": str(learning_change.team_id),
                        "task_id": str(task.id),
                        "target_binding": target_binding,
                        "evidence_basis_hash": learning_change.evidence_basis_hash,
                        "proposal_hash": proposal_hash,
                    }
                ).removeprefix("sha256:")
                if learning_change.idempotency_key != expected_idempotency_key:
                    raise KnowledgeHistoryError(
                        "revision_proposal_idempotency_mismatch"
                    )
                content_fields = expected_draft_fields - {
                    "confidence_band",
                    "supporting_evidence_refs",
                    "contrary_evidence_refs",
                    "context_evidence_refs",
                }
                changed = any(
                    draft_payload[field] != previous_state[field]
                    for field in content_fields - {"confidence"}
                )
                try:
                    changed = changed or (
                        Decimal(str(draft_payload["confidence"]))
                        != Decimal(str(previous_state["confidence"]))
                    )
                except (InvalidOperation, ValueError) as error:
                    raise KnowledgeHistoryError(
                        "revision_confidence_invalid"
                    ) from error
                if not changed:
                    raise KnowledgeHistoryError("revision_candidate_no_content_change")
                if proposal_state.get("target_binding") is not None:
                    raise KnowledgeHistoryError("revision_payload_target_field_invalid")
            except (KnowledgeHistoryError, KeyError, TypeError, ValueError) as error:
                raise TaskNotFinalizable(
                    f"learning_change_revise_target_invalid:{error}"
                ) from error
        elif learning_change.operation == "revalidate":
            expected_state_keys = {
                "schema_version",
                "rationale",
                "target_binding",
                "evidence_basis_hash",
                "evidence_case_count",
                "proposal_hash",
            }
            if (
                learning_change.target_id is None
                or not isinstance(learning_change.previous_state, dict)
                or not isinstance(proposal_state, dict)
                or set(proposal_state) != expected_state_keys
                or proposal_state.get("schema_version")
                != "r7b-revalidation-proposal-v1"
                or not isinstance(proposal_state.get("rationale"), str)
                or not proposal_state["rationale"].strip()
                or len(proposal_state["rationale"]) > 2_000
                or not isinstance(proposal_state.get("target_binding"), dict)
            ):
                raise TaskNotFinalizable("learning_change_revalidate_shape_invalid")
            unsigned_state = {
                key: value
                for key, value in proposal_state.items()
                if key != "proposal_hash"
            }
            from core.evaluations import _sha256_json as _proposal_sha256_json

            expected_proposal_hash = _proposal_sha256_json(unsigned_state)
            if proposal_hash != expected_proposal_hash:
                raise TaskNotFinalizable(
                    "learning_change_revalidation_proposal_hash_mismatch"
                )
            try:
                raw_state = learning_change.previous_state.get("state")
                if not isinstance(raw_state, dict):
                    raise KnowledgeHistoryError("snapshot_state_invalid")
                pointer = UUID(raw_state.get("current_learning_change_id"))
                previous_state, reconstructed = decode_state_snapshot(
                    learning_change.previous_state,
                    learning_change_id=pointer,
                    operation="revalidate",
                    allow_legacy_root=False,
                )
                target = session.scalar(
                    select(KnowledgeItem)
                    .where(
                        KnowledgeItem.id == learning_change.target_id,
                        KnowledgeItem.team_id == learning_change.team_id,
                    )
                    .with_for_update()
                )
                if target is None or reconstructed:
                    raise KnowledgeHistoryError("revalidation_target_missing_or_legacy")
                live_state = knowledge_item_state(target)
                content_hash = knowledge_item_content_hash(target)
                if (
                    previous_state["id"] != str(target.id)
                    or previous_state["team_id"] != str(target.team_id)
                    or previous_state["status"] != "needs_review"
                    or target.status != "needs_review"
                    or live_state != previous_state
                    or target.version != previous_state["version"]
                    or target.current_learning_change_id != pointer
                ):
                    raise KnowledgeHistoryError("revalidation_target_stale")
                reconstruct_knowledge_item_history(session, target)
                target_binding = {
                    "target_knowledge_item_id": str(target.id),
                    "target_current_learning_change_id": previous_state[
                        "current_learning_change_id"
                    ],
                    "target_content_version": previous_state["version"],
                    "target_content_hash": content_hash,
                    "target_content_hash_scheme": (
                        "watch.r7b.knowledge-content.v2"
                    ),
                    "target_state_hash": learning_change.previous_state[
                        "snapshot_hash"
                    ],
                }
                if (
                    proposal_state["target_binding"] != target_binding
                    or proposal_state.get("evidence_basis_hash")
                    != learning_change.evidence_basis_hash
                    or learning_change.idempotency_key
                    != "r7b-revalidate-proposal-v1:"
                    + _proposal_sha256_json(
                        {
                            "team_id": str(learning_change.team_id),
                            "task_id": str(task.id),
                            **unsigned_state,
                        }
                    ).removeprefix("sha256:")
                ):
                    raise KnowledgeHistoryError(
                        "revalidation_target_binding_or_idempotency_mismatch"
                    )
            except (KnowledgeHistoryError, KeyError, TypeError, ValueError) as error:
                raise TaskNotFinalizable(
                    f"learning_change_revalidate_target_invalid:{error}"
                ) from error

        elif learning_change.operation == "retire":
            expected_state_keys = {
                "proposal_hash",
                "evidence_basis_hash",
                "operator_rationale",
            }
            if (
                learning_change.target_id is None
                or not isinstance(learning_change.previous_state, dict)
                or not isinstance(proposal_state, dict)
                or set(proposal_state) != expected_state_keys
            ):
                raise TaskNotFinalizable("learning_change_retire_shape_invalid")
            from core.evaluations import _sha256_json as _proposal_sha256_json
            from core.knowledge_lifecycle import (
                PROPOSED_STATE_HASH_DOMAIN,
                KnowledgeLifecycleAssessmentError,
                _domain_hash,
                _normalize_json,
                validate_operator_rationale,
            )
            from core.learning_history import KNOWLEDGE_CONTENT_HASH_SCHEME

            session.scalar(
                select(Team).where(Team.id == task.team_id).with_for_update()
            )
            try:
                rationale = validate_operator_rationale(
                    proposal_state.get("operator_rationale")
                )
                raw_state = learning_change.previous_state.get("state")
                if not isinstance(raw_state, dict):
                    raise KnowledgeHistoryError("snapshot_state_invalid")
                pointer = UUID(raw_state.get("current_learning_change_id"))
                previous_state, reconstructed = decode_state_snapshot(
                    learning_change.previous_state,
                    learning_change_id=pointer,
                    operation="retire",
                    allow_legacy_root=False,
                )
                target = session.scalar(
                    select(KnowledgeItem)
                    .where(
                        KnowledgeItem.id == learning_change.target_id,
                        KnowledgeItem.team_id == learning_change.team_id,
                    )
                    .with_for_update()
                )
                if target is None or reconstructed:
                    raise KnowledgeHistoryError("retirement_target_missing_or_legacy")
                live_state = knowledge_item_state(target)
                content_hash = knowledge_item_content_hash(target)
                if (
                    previous_state["id"] != str(target.id)
                    or previous_state["team_id"] != str(target.team_id)
                    or previous_state["status"] not in {"active", "needs_review"}
                    or target.status not in {"active", "needs_review"}
                    or previous_state["superseded_by_id"] is not None
                    or target.superseded_by_id is not None
                    or live_state != previous_state
                    or target.version != previous_state["version"]
                    or target.current_learning_change_id != pointer
                ):
                    raise KnowledgeHistoryError("retirement_target_stale")
                reconstruct_knowledge_item_history(session, target)
                target_binding = {
                    "target_knowledge_item_id": str(target.id),
                    "target_current_learning_change_id": previous_state[
                        "current_learning_change_id"
                    ],
                    "target_content_version": previous_state["version"],
                    "target_content_hash": content_hash,
                    "target_content_hash_scheme": KNOWLEDGE_CONTENT_HASH_SCHEME,
                    "target_state_hash": learning_change.previous_state[
                        "snapshot_hash"
                    ],
                }
                unsigned_state = {
                    "target_binding": target_binding,
                    "evidence_basis_hash": learning_change.evidence_basis_hash,
                    "operator_rationale": rationale,
                }
                expected_proposal_hash = _proposal_sha256_json(unsigned_state)
                expected_idempotency_key = "r7b-retire-v1:" + _proposal_sha256_json(
                    {
                        "team_id": str(learning_change.team_id),
                        "task_id": str(task.id),
                        "target_binding": target_binding,
                        "evidence_basis_hash": learning_change.evidence_basis_hash,
                        "operator_rationale": rationale,
                        "operator_id": _canonical_retirement_operator_id(
                            session, learning_change
                        ),
                    }
                ).removeprefix("sha256:")
                proposed_state_hash = _domain_hash(
                    PROPOSED_STATE_HASH_DOMAIN, _normalize_json(proposal_state)
                )
                provenance = session.get(
                    LearningChangeOperatorProvenance, learning_change.id
                )
                if (
                    provenance is None
                    or provenance.team_id != learning_change.team_id
                    or not provenance.issuer.strip()
                    or not provenance.subject.strip()
                    or proposal_state.get("proposal_hash") != expected_proposal_hash
                    or proposal_state.get("evidence_basis_hash")
                    != learning_change.evidence_basis_hash
                    or learning_change.idempotency_key != expected_idempotency_key
                ):
                    raise KnowledgeHistoryError("retirement_proposal_binding_invalid")
            except (
                KnowledgeHistoryError,
                KnowledgeLifecycleAssessmentError,
                KeyError,
                TypeError,
                ValueError,
            ) as error:
                raise TaskNotFinalizable(
                    f"learning_change_retire_target_invalid:{error}"
                ) from error

        elif learning_change.operation == "supersede":
            from core.evaluations import _sha256_json as _proposal_sha256_json
            from core.knowledge_lifecycle import (
                PROPOSED_STATE_HASH_DOMAIN,
                SUCCESSOR_REQUEST_FIELDS,
                KnowledgeLifecycleAssessmentError,
                _domain_hash,
                _normalize_json,
                validate_operator_rationale,
            )
            from core.learning_history import KNOWLEDGE_CONTENT_HASH_SCHEME
            from core.operator_approval import canonical_operator_identity

            expected_state_keys = {
                "proposal_hash",
                "evidence_basis_hash",
                "operator_rationale",
                *SUCCESSOR_REQUEST_FIELDS,
            }
            if (
                learning_change.target_id is None
                or not isinstance(learning_change.previous_state, dict)
                or set(proposal_state) != expected_state_keys
            ):
                raise TaskNotFinalizable("learning_change_supersede_shape_invalid")
            team = session.scalar(
                select(Team).where(Team.id == task.team_id).with_for_update()
            )
            if team is None or team.status != "active":
                raise TaskNotFinalizable("learning_change_supersede_team_invalid")
            try:
                rationale = validate_operator_rationale(
                    proposal_state.get("operator_rationale")
                )
                raw_state = learning_change.previous_state.get("state")
                if not isinstance(raw_state, dict):
                    raise KnowledgeHistoryError("snapshot_state_invalid")
                pointer = UUID(raw_state.get("current_learning_change_id"))
                previous_state, reconstructed = decode_state_snapshot(
                    learning_change.previous_state,
                    learning_change_id=pointer,
                    operation="supersede",
                    allow_legacy_root=False,
                )
                raw_successor_id = proposal_state.get(
                    "successor_knowledge_item_id"
                )
                successor_id = UUID(raw_successor_id)
                item_ids = sorted((learning_change.target_id, successor_id), key=str)
                items = list(session.scalars(
                    select(KnowledgeItem)
                    .where(
                        KnowledgeItem.team_id == task.team_id,
                        KnowledgeItem.id.in_(item_ids),
                    )
                    .order_by(KnowledgeItem.id.asc())
                    .with_for_update()
                ))
                if len(items) != 2:
                    raise KnowledgeHistoryError("supersede_item_missing")
                item_map = {item.id: item for item in items}
                target = item_map[learning_change.target_id]
                successor = item_map[successor_id]
                live_state = knowledge_item_state(target)
                target_content_hash = knowledge_item_content_hash(target)
                successor_state = knowledge_item_state(successor)
                successor_snapshot = encode_state_snapshot(successor_state)
                successor_content_hash = knowledge_item_content_hash(successor)
                reconstruct_knowledge_item_history(session, target)
                reconstruct_knowledge_item_history(session, successor)
                if (
                    reconstructed
                    or target.status not in {"active", "needs_review"}
                    or target.superseded_by_id is not None
                    or live_state != previous_state
                    or target.version != previous_state["version"]
                    or target.current_learning_change_id != pointer
                    or successor.id == target.id
                    or successor.team_id != team.id
                    or successor.supersedes_item_id != target.id
                    or successor.status != "active"
                    or successor.review_after is None
                    or successor.review_after <= observation.observed_at
                ):
                    raise KnowledgeHistoryError("supersede_target_or_candidate_stale")
                candidates = list(session.scalars(
                    select(KnowledgeItem.id).where(
                        KnowledgeItem.team_id == team.id,
                        KnowledgeItem.supersedes_item_id == target.id,
                        KnowledgeItem.status != "retired",
                    )
                ))
                if candidates != [successor.id]:
                    raise KnowledgeHistoryError("supersede_successor_not_unique")
                origin = session.get(
                    LearningChange, successor.origin_learning_change_id
                )
                if (
                    origin is None
                    or origin.team_id != team.id
                    or origin.operation != "create"
                    or origin.status != "accepted"
                ):
                    raise KnowledgeHistoryError("supersede_successor_not_accepted")
                target_binding = {
                    "target_knowledge_item_id": str(target.id),
                    "target_current_learning_change_id": str(pointer),
                    "target_content_version": previous_state["version"],
                    "target_content_hash": target_content_hash,
                    "target_content_hash_scheme": KNOWLEDGE_CONTENT_HASH_SCHEME,
                    "target_state_hash": learning_change.previous_state[
                        "snapshot_hash"
                    ],
                }
                successor_binding = {
                    "successor_knowledge_item_id": str(successor.id),
                    "successor_team_id": str(successor.team_id),
                    "successor_current_learning_change_id": str(
                        successor.current_learning_change_id
                    ),
                    "successor_content_version": successor.version,
                    "successor_content_hash": successor_content_hash,
                    "successor_content_hash_scheme": KNOWLEDGE_CONTENT_HASH_SCHEME,
                    "successor_status": successor.status,
                    "successor_review_after": successor_state["review_after"],
                    "successor_state_hash": successor_snapshot["snapshot_hash"],
                }
                unsigned_state = {
                    "evidence_basis_hash": learning_change.evidence_basis_hash,
                    "operator_rationale": rationale,
                    **successor_binding,
                }
                expected_proposal_hash = _proposal_sha256_json({
                    "predecessor_binding": target_binding,
                    **unsigned_state,
                })
                proposed_state_hash = _domain_hash(
                    PROPOSED_STATE_HASH_DOMAIN, _normalize_json(proposal_state)
                )
                provenance = session.get(
                    LearningChangeOperatorProvenance, learning_change.id
                )
                if (
                    provenance is None
                    or provenance.team_id != learning_change.team_id
                    or not provenance.issuer.strip()
                    or not provenance.subject.strip()
                    or proposal_state.get("proposal_hash") != expected_proposal_hash
                    or proposal_state.get("evidence_basis_hash")
                    != learning_change.evidence_basis_hash
                    or learning_change.idempotency_key
                    != "r7b-supersede-v1:"
                    + _proposal_sha256_json({
                        "team_id": str(learning_change.team_id),
                        "task_id": str(task.id),
                        "predecessor_binding": target_binding,
                        "successor_binding": successor_binding,
                        "evidence_basis_hash": learning_change.evidence_basis_hash,
                        "operator_rationale": rationale,
                        "operator_id": canonical_operator_identity(
                            provenance.issuer, provenance.subject
                        ),
                    }).removeprefix("sha256:")
                ):
                    raise KnowledgeHistoryError(
                        "supersede_proposal_binding_invalid"
                    )
            except (
                KnowledgeHistoryError,
                KnowledgeLifecycleAssessmentError,
                KeyError,
                TypeError,
                ValueError,
            ) as error:
                raise TaskNotFinalizable(
                    f"learning_change_supersede_binding_invalid:{error}"
                ) from error

        if learning_change.operation in {"create", "revise"}:
            charge = session.scalar(
                select(TaskGenerationCharge).where(
                    TaskGenerationCharge.task_id == task.id,
                    TaskGenerationCharge.attempt_count == task.attempt_count,
                    TaskGenerationCharge.operation == "experience_distillation",
                )
            )
            if charge is None or charge.status != "reconciled":
                raise TaskNotFinalizable(
                    "experience_distillation_cost_not_reconciled"
                )
            generation_charge_id: str | None = str(charge.id)
        else:
            any_charge = session.scalar(
                select(TaskGenerationCharge.id).where(
                    TaskGenerationCharge.task_id == task.id,
                    TaskGenerationCharge.operation == "experience_distillation",
                )
            )
            if any_charge is not None:
                raise TaskNotFinalizable(
                    "revalidation_proposal_must_not_create_generation_charge"
                )
            generation_charge_id = None

        proposal_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == task.id,
                    Event.type == "learning_change_proposed",
                )
            )
        )
        if len(proposal_events) != 1:
            raise TaskNotFinalizable("learning_change_proposal_event_missing")
        expected_event: dict[str, Any] = {
            "learning_change_id": str(learning_change.id),
            "operation": learning_change.operation,
            "evidence_basis_hash": learning_change.evidence_basis_hash,
            "proposal_hash": proposal_hash,
            "evaluation_ids": [
                item.get("evaluation_id") for item in learning_change.evidence_basis
            ],
            "generation_charge_id": generation_charge_id,
            "attempt_count": task.attempt_count,
        }
        if learning_change.operation in {"create", "revise"}:
            expected_event["kind"] = proposal_state.get("kind")
        if learning_change.operation in {"revise", "revalidate", "retire", "supersede"}:
            expected_event["target_binding"] = target_binding
        if learning_change.operation in {"retire", "supersede"}:
            expected_event["proposed_state_hash"] = proposed_state_hash
        if successor_binding is not None:
            expected_event["successor_binding"] = successor_binding
        if supersedes_target_binding is not None:
            expected_event["supersedes_item_id"] = proposal_state[
                "supersedes_item_id"
            ]
            expected_event["supersedes_target_binding"] = supersedes_target_binding
        if proposal_events[0].payload != expected_event:
            raise TaskNotFinalizable("learning_change_proposal_event_mismatch")

    @staticmethod
    def _validate_failure(failure: FailureObservation) -> None:
        if failure.observed_at.tzinfo is None or (
            failure.observed_at.utcoffset() is None
        ):
            raise TaskNotFinalizable("observed_at_not_timezone_aware")
        if isinstance(failure.attempt, bool) or failure.attempt < 1:
            raise TaskNotFinalizable("invalid_attempt")
        if not isinstance(failure.reason, str) or not failure.reason.strip():
            raise TaskNotFinalizable("failure_reason_required")

    @staticmethod
    def _terminal_observation(
        failure: FailureObservation,
    ) -> TerminalObservation:
        """Adapt a failure report to the single terminal finalization path."""
        return TerminalObservation(
            task_id=failure.task_id,
            attempt=failure.attempt,
            result_category="terminal_failure",
            observed_at=failure.observed_at,
            failure_reason=failure.reason,
        )

    @staticmethod
    def _validate_observation(observation: TerminalObservation) -> None:
        if observation.result_category not in _RESULT_CATEGORIES:
            raise TaskNotFinalizable("invalid_result_category")
        if observation.observed_at.tzinfo is None or (
            observation.observed_at.utcoffset() is None
        ):
            raise TaskNotFinalizable("observed_at_not_timezone_aware")
        if isinstance(observation.attempt, bool) or observation.attempt < 1:
            raise TaskNotFinalizable("invalid_attempt")
        if observation.result_category == "terminal_stopped":
            if (
                observation.stopped_reason not in {
                    "decay_task_superseded",
                    "decay_execution_limit_exceeded",
                }
                or observation.failure_reason is not None
                or observation.decay_execution is not None
                or observation.signals
                or observation.evaluation_id is not None
                or observation.learning_change_id is not None
                or observation.strategy_event_id is not None
                or observation.plan_id is not None
                or observation.plan_event_id is not None
                or observation.knowledge_quality_assessment_id is not None
                or observation.knowledge_revalidation_assessment_id is not None
                or observation.knowledge_lifecycle_assessment_id is not None
                or observation.resolution is not None
                or observation.signal_triage is not None
            ):
                raise TaskNotFinalizable("invalid_terminal_stopped_observation")
            return
        if observation.result_category == "success_decay_applied":
            from core.decay_identity import is_canonical_decay_timestamp

            execution = observation.decay_execution
            if (
                not isinstance(execution, DecayExecutionObservation)
                or observation.failure_reason is not None
                or observation.stopped_reason is not None
                or observation.signals
                or observation.evaluation_id is not None
                or observation.learning_change_id is not None
                or observation.strategy_event_id is not None
                or observation.plan_id is not None
                or observation.plan_event_id is not None
                or observation.knowledge_quality_assessment_id is not None
                or observation.knowledge_revalidation_assessment_id is not None
                or observation.knowledge_lifecycle_assessment_id is not None
                or observation.resolution is not None
                or observation.signal_triage is not None
                or any(
                    not isinstance(value, str)
                    or len(value) != 71
                    or not value.startswith("sha256:")
                    or any(char not in "0123456789abcdef" for char in value[7:])
                    for value in (
                        execution.manifest_content_hash,
                        execution.envelope_integrity_hash,
                        execution.plan_hash,
                        execution.semantic_request_fingerprint,
                    )
                )
                or not isinstance(execution.manifest_snapshot_ref, str)
                or len(execution.manifest_snapshot_ref) != 78
                or not execution.manifest_snapshot_ref.startswith("snap://sha256/")
                or any(
                    char not in "0123456789abcdef"
                    for char in execution.manifest_snapshot_ref[14:]
                )
                or type(execution.clock_rebase_generation) is not int
                or execution.clock_rebase_generation < 0
                or not isinstance(execution.as_of, str)
                or not is_canonical_decay_timestamp(execution.as_of)
            ):
                raise TaskNotFinalizable("invalid_decay_execution_observation")
            return
        if (
            observation.decay_execution is not None
            or observation.stopped_reason is not None
        ):
            raise TaskNotFinalizable("decay_observation_fields_not_allowed")
        triage = observation.signal_triage
        if observation.result_category == "success_signal_triaged":
            deferred_reasons = {
                "no_eligible_thread",
                "ambiguous_thread_match",
                "insufficient_evidence",
                "no_compatible_evidence",
                "evidence_limit_exceeded",
                "dormant_thread_requires_reactivation",
            }
            if (
                not isinstance(triage, SignalTriageObservation)
                or type(triage.schema_version) is not int
                or triage.schema_version != 1
                or not isinstance(observation.task_id, UUID)
                or not isinstance(triage.signal_id, UUID)
                or type(observation.attempt) is not int
                or not isinstance(triage.disposition, str)
                or triage.disposition not in {"matched", "duplicate", "deferred"}
                or not isinstance(triage.explanation, str)
                or not triage.explanation.strip()
                or observation.signals != ()
                or observation.evaluation_id is not None
                or observation.learning_change_id is not None
                or observation.strategy_event_id is not None
                or observation.plan_id is not None
                or observation.plan_event_id is not None
                or observation.knowledge_quality_assessment_id is not None
                or observation.knowledge_revalidation_assessment_id is not None
                or observation.knowledge_lifecycle_assessment_id is not None
                or observation.resolution is not None
                or observation.failure_reason is not None
            ):
                raise TaskNotFinalizable("invalid_signal_triage_observation")
            if triage.disposition == "matched":
                valid_matrix = (
                    isinstance(triage.thread_id, UUID)
                    and triage.duplicate_of_signal_id is None
                    and triage.reason_code is None
                )
            elif triage.disposition == "duplicate":
                valid_matrix = (
                    triage.thread_id is None
                    and isinstance(triage.duplicate_of_signal_id, UUID)
                    and triage.duplicate_of_signal_id != triage.signal_id
                    and triage.reason_code is None
                )
            else:
                valid_matrix = (
                    triage.thread_id is None
                    and triage.duplicate_of_signal_id is None
                    and isinstance(triage.reason_code, str)
                    and triage.reason_code in deferred_reasons
                )
            if not valid_matrix:
                raise TaskNotFinalizable("invalid_signal_triage_reference_matrix")
            if observation.observed_at.tzinfo is None or (
                observation.observed_at.utcoffset() is None
            ):
                raise TaskNotFinalizable("observed_at_not_timezone_aware")
            if isinstance(observation.attempt, bool) or observation.attempt < 1:
                raise TaskNotFinalizable("invalid_attempt")
            return
        if triage is not None:
            raise TaskNotFinalizable("signal_triage_not_allowed")
        if observation.observed_at.tzinfo is None or (
            observation.observed_at.utcoffset() is None
        ):
            raise TaskNotFinalizable("observed_at_not_timezone_aware")
        if isinstance(observation.attempt, bool) or observation.attempt < 1:
            raise TaskNotFinalizable("invalid_attempt")
        resolution = observation.resolution
        if resolution is not None:
            if (
                observation.result_category != "success_operator_update_committed"
                or not isinstance(resolution, ThreadResolutionObservation)
                or resolution.operation != "resolve_thread"
                or not isinstance(resolution.thread_id, UUID)
                or not isinstance(resolution.from_status, str)
                or resolution.from_status not in {"active", "dormant"}
                or resolution.to_status != "resolved"
                or not isinstance(resolution.reason, str)
                or not resolution.reason.strip()
                or len(resolution.reason) > 2000
                or not isinstance(resolution.resolved_event_id, UUID)
                or observation.signals
                or observation.evaluation_id is not None
                or observation.learning_change_id is not None
                or observation.strategy_event_id is not None
                or observation.plan_id is not None
                or observation.plan_event_id is not None
                or observation.knowledge_quality_assessment_id is not None
                or observation.knowledge_revalidation_assessment_id is not None
                or observation.knowledge_lifecycle_assessment_id is not None
            ):
                raise TaskNotFinalizable("invalid_operator_update_resolution")
        if observation.result_category in _SUCCESS_CATEGORIES:
            if observation.failure_reason is not None:
                raise TaskNotFinalizable("failure_reason_not_allowed")
            if observation.result_category == "success_signal_created":
                if not observation.signals:
                    raise TaskNotFinalizable("signal_evidence_required")
                if (
                    observation.evaluation_id is not None
                    or observation.knowledge_lifecycle_assessment_id is not None
                ):
                    raise TaskNotFinalizable("terminal_evidence_not_allowed")
            elif observation.result_category in _EVALUATION_SUCCESS_CATEGORIES:
                if observation.evaluation_id is None:
                    raise TaskNotFinalizable("evaluation_id_required")
                if (
                    observation.signals
                    or observation.learning_change_id is not None
                    or observation.knowledge_lifecycle_assessment_id is not None
                ):
                    raise TaskNotFinalizable("terminal_evidence_not_allowed")
            elif observation.result_category in (
                _LEARNING_CHANGE_SUCCESS_CATEGORIES
                | _LEARNING_CHANGE_DECISION_SUCCESS_CATEGORIES
            ):
                if observation.learning_change_id is None:
                    raise TaskNotFinalizable("learning_change_id_required")
                if (
                    observation.signals
                    or observation.evaluation_id is not None
                    or observation.knowledge_lifecycle_assessment_id is not None
                ):
                    raise TaskNotFinalizable("terminal_evidence_not_allowed")
            elif observation.result_category in _STRATEGY_SUCCESS_CATEGORIES:
                if observation.strategy_event_id is None:
                    raise TaskNotFinalizable("strategy_event_id_required")
                if (
                    observation.signals
                    or observation.evaluation_id is not None
                    or observation.learning_change_id is not None
                    or observation.plan_id is not None
                    or observation.plan_event_id is not None
                    or observation.knowledge_lifecycle_assessment_id is not None
                ):
                    raise TaskNotFinalizable("terminal_evidence_not_allowed")
            elif observation.result_category in _PLAN_SUCCESS_CATEGORIES:
                if observation.plan_id is None or observation.plan_event_id is None:
                    raise TaskNotFinalizable("plan_result_identity_required")
                if (
                    observation.signals
                    or observation.evaluation_id is not None
                    or observation.learning_change_id is not None
                    or observation.strategy_event_id is not None
                    or observation.knowledge_lifecycle_assessment_id is not None
                ):
                    raise TaskNotFinalizable("terminal_evidence_not_allowed")
            elif observation.result_category in _KNOWLEDGE_QUALITY_SUCCESS_CATEGORIES:
                if observation.knowledge_quality_assessment_id is None:
                    raise TaskNotFinalizable("knowledge_quality_assessment_id_required")
                if (
                    observation.signals
                    or observation.evaluation_id is not None
                    or observation.learning_change_id is not None
                    or observation.strategy_event_id is not None
                    or observation.plan_id is not None
                    or observation.plan_event_id is not None
                    or observation.knowledge_revalidation_assessment_id is not None
                    or observation.knowledge_lifecycle_assessment_id is not None
                ):
                    raise TaskNotFinalizable("terminal_evidence_not_allowed")
            elif (
                observation.result_category
                in _KNOWLEDGE_REVALIDATION_SUCCESS_CATEGORIES
            ):
                if observation.knowledge_revalidation_assessment_id is None:
                    raise TaskNotFinalizable(
                        "knowledge_revalidation_assessment_id_required"
                    )
                if (
                    observation.signals
                    or observation.evaluation_id is not None
                    or observation.learning_change_id is not None
                    or observation.strategy_event_id is not None
                    or observation.plan_id is not None
                    or observation.plan_event_id is not None
                    or observation.knowledge_quality_assessment_id is not None
                    or observation.knowledge_lifecycle_assessment_id is not None
                ):
                    raise TaskNotFinalizable("terminal_evidence_not_allowed")
            elif (
                observation.result_category
                in _KNOWLEDGE_LIFECYCLE_SUCCESS_CATEGORIES
            ):
                if observation.knowledge_lifecycle_assessment_id is None:
                    raise TaskNotFinalizable(
                        "knowledge_lifecycle_assessment_id_required"
                    )
                if (
                    observation.signals
                    or observation.evaluation_id is not None
                    or observation.learning_change_id is not None
                    or observation.strategy_event_id is not None
                    or observation.plan_id is not None
                    or observation.plan_event_id is not None
                    or observation.knowledge_quality_assessment_id is not None
                    or observation.knowledge_revalidation_assessment_id is not None
                ):
                    raise TaskNotFinalizable("terminal_evidence_not_allowed")
            elif (observation.signals or observation.evaluation_id is not None
                or observation.learning_change_id is not None
                or observation.strategy_event_id is not None
                or observation.plan_id is not None
                or observation.plan_event_id is not None
                or observation.knowledge_quality_assessment_id is not None
                or observation.knowledge_revalidation_assessment_id is not None
                or observation.knowledge_lifecycle_assessment_id is not None):
                raise TaskNotFinalizable("terminal_evidence_not_allowed")
            return

        if (
            observation.evaluation_id is not None
            or observation.learning_change_id is not None
            or observation.strategy_event_id is not None
            or observation.plan_id is not None
            or observation.plan_event_id is not None
            or observation.knowledge_quality_assessment_id is not None
            or observation.knowledge_revalidation_assessment_id is not None
            or observation.knowledge_lifecycle_assessment_id is not None
        ):
            raise TaskNotFinalizable("terminal_evidence_not_allowed")
        if not observation.failure_reason or not observation.failure_reason.strip():
            raise TaskNotFinalizable("failure_reason_required")
        if observation.signals:
            raise TaskNotFinalizable("signal_evidence_not_allowed")

    @staticmethod
    def _observation_payload(observation: TerminalObservation) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "attempt": observation.attempt,
            "failure_reason": observation.failure_reason,
            "observed_at": _timestamp(observation.observed_at),
            "result_category": observation.result_category,
            "signals": [
                {
                    "content_hash": evidence.content_hash,
                    "signal_id": str(evidence.signal_id),
                    "snapshot_ref": evidence.snapshot_ref,
                }
                for evidence in observation.signals
            ],
        }
        if observation.stopped_reason is not None:
            payload["stopped_reason"] = observation.stopped_reason
        if observation.decay_execution is not None:
            payload["decay_execution"] = {
                "manifest_snapshot_ref": (
                    observation.decay_execution.manifest_snapshot_ref
                ),
                "manifest_content_hash": (
                    observation.decay_execution.manifest_content_hash
                ),
                "envelope_integrity_hash": (
                    observation.decay_execution.envelope_integrity_hash
                ),
                "plan_hash": observation.decay_execution.plan_hash,
                "as_of": observation.decay_execution.as_of,
                "semantic_request_fingerprint": (
                    observation.decay_execution.semantic_request_fingerprint
                ),
                "clock_rebase_generation": (
                    observation.decay_execution.clock_rebase_generation
                ),
            }
        if observation.evaluation_id is not None:
            payload["evaluation_id"] = str(observation.evaluation_id)
        if observation.learning_change_id is not None:
            payload["learning_change_id"] = str(observation.learning_change_id)
        if observation.strategy_event_id is not None:
            payload["strategy_event_id"] = str(observation.strategy_event_id)
        if observation.plan_id is not None:
            payload["plan_id"] = str(observation.plan_id)
        if observation.plan_event_id is not None:
            payload["plan_event_id"] = str(observation.plan_event_id)
        if observation.knowledge_quality_assessment_id is not None:
            payload["knowledge_quality_assessment_id"] = str(
                observation.knowledge_quality_assessment_id
            )
        if observation.knowledge_revalidation_assessment_id is not None:
            payload["knowledge_revalidation_assessment_id"] = str(
                observation.knowledge_revalidation_assessment_id
            )
        if observation.knowledge_lifecycle_assessment_id is not None:
            payload["knowledge_lifecycle_assessment_id"] = str(
                observation.knowledge_lifecycle_assessment_id
            )
        if observation.signal_triage is not None:
            payload["signal_triage"] = {
                "schema_version": observation.signal_triage.schema_version,
                "signal_id": str(observation.signal_triage.signal_id),
                "disposition": observation.signal_triage.disposition,
                "thread_id": (
                    str(observation.signal_triage.thread_id)
                    if observation.signal_triage.thread_id is not None
                    else None
                ),
                "duplicate_of_signal_id": (
                    str(observation.signal_triage.duplicate_of_signal_id)
                    if observation.signal_triage.duplicate_of_signal_id is not None
                    else None
                ),
                "reason_code": observation.signal_triage.reason_code,
                "explanation": observation.signal_triage.explanation,
            }
        if observation.resolution is not None:
            payload["resolution"] = {
                "operation": observation.resolution.operation,
                "thread_id": str(observation.resolution.thread_id),
                "from_status": observation.resolution.from_status,
                "to_status": observation.resolution.to_status,
                "reason": observation.resolution.reason,
                "resolved_event_id": str(
                    observation.resolution.resolved_event_id
                ),
            }
        return payload

    def _store_snapshot(self, content: bytes) -> tuple[str, str]:
        if self._snapshot_store is None:
            raise TaskNotFinalizable("snapshot_store_not_configured")
        return self._snapshot_store.put(content)

    @staticmethod
    def _prior_terminal(session: Session, task_id: UUID) -> Outcome | None:
        return session.scalar(
            select(Outcome).where(
                Outcome.recorded_by_task_id == task_id,
                Outcome.outcome_type == "task_execution",
            )
        )

    @staticmethod
    def _retry_disposition(session: Session, task_id: UUID, attempt: int) -> str:
        """Classify the durable retry record for one attempt.

        Returns ``"absent"`` when the attempt has no retry Event, ``"committed"``
        when exactly one complete ``task_attempt_failed``/``task_retry_scheduled``
        pair exists, and ``"corrupt"`` when the pair is incomplete or duplicated.
        The committed Events are the durable record; no separate marker is added.
        """
        counts: dict[str, int] = {}
        for event in session.scalars(
            select(Event).where(
                Event.task_id == task_id,
                Event.type.in_(_RETRY_EVENTS),
                Event.payload["attempt_count"].as_integer() == attempt,
            )
        ):
            counts[event.type] = counts.get(event.type, 0) + 1

        if not counts:
            return "absent"
        if counts == {"task_attempt_failed": 1, "task_retry_scheduled": 1}:
            return "committed"
        return "corrupt"

    def _replay(
        self,
        session: Session,
        task: Task,
        prior: Outcome,
        payload: dict[str, Any],
        observation: TerminalObservation,
    ) -> FinalizationResult:
        """Return the committed terminal result, or reject a conflict."""
        if (
            task.task_type == "triage_signal"
            and observation.result_category == "success_signal_triaged"
        ):
            from core.triage_finalizer import validate_triage_replay

            return validate_triage_replay(
                session,
                task=task,
                prior=prior,
                payload=payload,
                observation=observation,
                snapshot_store=self._snapshot_store,
            )
        if prior.observation_snapshot_ref is None:
            raise TaskNotFinalizable("recorded_terminal_outcome_corrupt")
        if task.task_type == "apply_decay":
            if self._snapshot_store is None:
                raise TaskNotFinalizable("decay_snapshot_store_required")
            from core.decay_executor import validate_decay_replay

            validate_decay_replay(
                session,
                task=task,
                outcome=prior,
                snapshot_store=self._snapshot_store,
            )
        stored = self._snapshot_store.read(prior.observation_snapshot_ref)  # type: ignore[union-attr]  # noqa: E501
        if _canonical_json(payload).encode("utf-8") != stored:
            raise TaskNotFinalizable("task_outcome_conflict")

        expected_status = (
            "done"
            if observation.result_category in _SUCCESS_CATEGORIES
            else "stopped"
            if observation.result_category == "terminal_stopped"
            else "failed"
        )
        if task.status != expected_status:
            raise TaskNotFinalizable("recorded_terminal_outcome_corrupt")

        expected_types = (
            ("task_completed",)
            if expected_status == "done"
            else ("task_stopped",)
            if expected_status == "stopped"
            else ("task_attempt_failed", "task_failed")
        )
        # Both failure Events may share a timestamp, so match by type rather
        # than relying on insertion order.
        #
        # Only the Events of the recorded terminal attempt define the terminal
        # disposition. Earlier retryable attempts also emit `task_attempt_failed`
        # with a lower `attempt_count`, so the attempt filter is what keeps a
        # legitimately retried Task from looking like duplicated terminal Events.
        # `observation.attempt` is the recorded attempt: the canonical payload
        # comparison above already proved it matches the committed observation.
        by_type: dict[str, Event] = {}
        for event in session.scalars(
            select(Event).where(
                Event.task_id == task.id,
                Event.type.in_(_TERMINAL_EVENTS + ("task_attempt_failed",)),
                Event.payload["attempt_count"].as_integer() == observation.attempt,
            )
        ):
            if event.type in by_type:
                raise TaskNotFinalizable("recorded_terminal_events_corrupt")
            by_type[event.type] = event
        if set(by_type) != set(expected_types):
            raise TaskNotFinalizable("recorded_terminal_events_corrupt")

        return FinalizationResult(
            task_id=task.id,
            status=task.status,
            attempt_count=task.attempt_count,
            event_ids=tuple(by_type[name].id for name in expected_types),
            outcome_id=prior.id,
            replayed=True,
        )

    @staticmethod
    def _require_prerequisites(session: Session, task: Task) -> None:
        if task.plan_id is None:
            if task.plan_action_id is not None:
                raise TaskNotEligible("plan_action_without_plan")
            return

        if task.plan_action_id is None:
            raise TaskNotEligible("plan_action_not_found")

        current = session.get(PlanAction, (task.plan_id, task.plan_action_id))
        if (
            current is None
            or not isinstance(current.action, dict)
            or current.action.get("id") != str(current.action_id)
        ):
            raise TaskNotEligible("plan_action_not_found")

        prerequisites = current.action.get("prerequisites")
        if not isinstance(prerequisites, list):
            raise TaskNotEligible("invalid_plan_action_prerequisites")

        action_ids: list[UUID] = []
        for raw_action_id in prerequisites:
            try:
                action_id = UUID(raw_action_id)
            except (TypeError, ValueError, AttributeError) as error:
                raise TaskNotEligible(
                    "invalid_plan_action_prerequisites"
                ) from error
            if not isinstance(raw_action_id, str) or str(action_id) != raw_action_id:
                raise TaskNotEligible("invalid_plan_action_prerequisites")
            action_ids.append(action_id)

        if len(set(action_ids)) != len(action_ids):
            raise TaskNotEligible("invalid_plan_action_prerequisites")
        if not action_ids:
            return

        actions = list(
            session.scalars(
                select(PlanAction).where(
                    PlanAction.plan_id == task.plan_id,
                    PlanAction.action_id.in_(action_ids),
                )
            )
        )
        actions_by_id = {item.action_id: item for item in actions}
        if len(actions_by_id) != len(action_ids) or any(
            action_id not in actions_by_id
            or not isinstance(actions_by_id[action_id].action, dict)
            or actions_by_id[action_id].action.get("id") != str(action_id)
            for action_id in action_ids
        ):
            raise TaskNotEligible("plan_prerequisite_not_done")

        predecessors = list(
            session.scalars(
                select(Task).where(
                    Task.plan_id == task.plan_id,
                    Task.plan_action_id.in_(action_ids),
                )
            )
        )
        predecessors_by_action: dict[UUID, Task] = {}
        for predecessor in predecessors:
            predecessor_action_id = predecessor.plan_action_id
            if (
                predecessor_action_id is None
                or predecessor_action_id in predecessors_by_action
            ):
                raise TaskNotEligible("plan_prerequisite_not_done")
            predecessors_by_action[predecessor_action_id] = predecessor
        if len(predecessors_by_action) != len(action_ids):
            raise TaskNotEligible("plan_prerequisite_not_done")

        ordered = sorted(
            (
                (predecessors_by_action[action_id].id, action_id)
                for action_id in action_ids
            ),
            key=lambda item: item[0],
        )
        for predecessor_id, action_id in ordered:
            locked_predecessor = scalar_with_lock(
                session,
                select(Task).where(
                    Task.id == predecessor_id,
                    Task.plan_id == task.plan_id,
                    Task.plan_action_id == action_id,
                ),
                model=Task,
                lock_mode=RowLockMode.SHARE,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_task(:id)"
                ),
                params={"id": predecessor_id},
            )
            if (
                locked_predecessor is None
                or locked_predecessor.status != "done"
            ):
                raise TaskNotEligible("plan_prerequisite_not_done")
