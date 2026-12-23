"""Canonical Operator-authorized Team activation and starter-Thread creation."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Literal
from uuid import UUID, uuid4, uuid5

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from core.control_room import insert_activate_team_task
from core.database_locking import (
    CanonicalLockCoordinator,
    LockAcquisitionError,
    RowLockMode,
    scalar_with_lock,
)
from core.models import Event, Task, Team, TeamPolicy, Thread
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
from core.policy import InvalidPolicyError, decay_policy

if TYPE_CHECKING:
    from core.task_runtime import TerminalObservation

TASK_TYPE = "activate_team"
REQUEST_EVENT_TYPE = "activate_team_requested"
COMMIT_EVENT_TYPE = "team_activated"
SUCCESS_RESULT_CATEGORY = "success_team_activated"
ALLOWED_WRITES = ("Team", "Thread")
TASK_BUDGET = {"max_tool_calls": 0, "max_cost_usd": 0.0}
MAX_ATTEMPTS = 3
MAX_STARTER_THREADS = 16
MAX_THREAD_TITLE_LENGTH = 500

_TASK_ID_NAMESPACE = UUID("8d5c2e2a-f47b-4b8c-87b8-2c00a70be2a1")
_STARTER_THREAD_ID_NAMESPACE = UUID("db19a220-880a-4e9a-a935-4ac8a246d60e")
_REQUEST_KEYS = {
    "schema_version", "task_id", "team_id", "policy_version", "operator_id",
    "idempotency_key", "idempotency_key_hash", "request_fingerprint",
    "starter_threads",
}
_COMMIT_KEYS = {
    "schema_version", "task_id", "team_id", "policy_version", "operator_id",
    "request_event_id", "attempt_count", "from_status", "to_status",
    "team_revision", "starter_thread_ids",
}


class ActivateTeamError(ValueError):
    """An activation request or commit is invalid or inconsistent."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ActivateTeamConflictError(ActivateTeamError):
    """An idempotency key or deterministic activation identity conflicts."""


class ActivateTeamValidationError(ActivateTeamError):
    """The Team, policy, request, or activation envelope is invalid."""


@dataclass(frozen=True)
class StarterThreadSpec:
    title: str
    domain: str | None = None


@dataclass(frozen=True)
class ActivateTeamRequest:
    team_id: UUID
    idempotency_key: str
    starter_threads: tuple[StarterThreadSpec, ...] = ()


@dataclass(frozen=True)
class ActivateTeamTaskCreationResult:
    outcome: Literal["created", "replayed"]
    task_id: UUID
    team_id: UUID
    policy_version: int
    request_event_id: UUID
    request_fingerprint: str


@dataclass(frozen=True)
class TeamActivationCommitResult:
    task_id: UUID
    team_id: UUID
    policy_version: int
    commit_event_id: UUID
    team_revision: int
    starter_thread_ids: tuple[UUID, ...]
    committed_at: datetime
    replayed: bool


@dataclass(frozen=True)
class _Envelope:
    request_event_id: UUID
    operator_id: str
    request_fingerprint: str
    starter_threads: tuple[StarterThreadSpec, ...]


class _RetryCreation(Exception):
    """Retry after a Team lock reveals a competing creator's committed Task."""


def _require_read_committed(session: Session) -> None:
    isolation: str = session.execute(
        text("SHOW transaction_isolation")
    ).scalar_one()
    if isolation != "read committed":
        raise ActivateTeamValidationError("activate_team_requires_read_committed")


def _operator_context(principal: object, team_id: UUID) -> str:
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
    grants = [grant for grant in principal.grants if grant.action == TASK_TYPE]
    if len(grants) != 1:
        raise OperatorNotAuthorized("operator_not_authorized_for_team_action")
    if not isinstance(grants[0].team_id, UUID):
        raise InvalidOperatorPrincipal("invalid_operator_grant_team")
    if grants[0].team_id != team_id:
        raise OperatorNotAuthorized("operator_not_authorized_for_team_action")
    return operator_id


def _idempotency_key(value: object) -> str:
    if (
        not isinstance(value, str) or not value or len(value) > 128
        or value != value.strip()
    ):
        raise ActivateTeamValidationError("activate_team_idempotency_key_invalid")
    return value


def _sha256(value: bytes) -> str:
    return "sha256:" + hashlib.sha256(value).hexdigest()


def _canonical_json(value: dict[str, object]) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")


def _normalize_specs(
    specs: object, team_domain: str
) -> tuple[StarterThreadSpec, ...]:
    if not isinstance(specs, tuple) or len(specs) > MAX_STARTER_THREADS:
        raise ActivateTeamValidationError(
            "activate_team_starter_thread_count_invalid"
        )
    result: list[StarterThreadSpec] = []
    seen: set[str] = set()
    for spec in specs:
        if not isinstance(spec, StarterThreadSpec):
            raise ActivateTeamValidationError("activate_team_starter_thread_invalid")
        title = spec.title
        if (
            not isinstance(title, str) or not title or title != title.strip()
            or len(title) > MAX_THREAD_TITLE_LENGTH
        ):
            raise ActivateTeamValidationError("activate_team_thread_title_invalid")
        canonical_title = title.casefold()
        if canonical_title in seen:
            raise ActivateTeamValidationError("activate_team_duplicate_thread_title")
        seen.add(canonical_title)
        if spec.domain is not None and spec.domain != team_domain:
            raise ActivateTeamValidationError(
                "activate_team_thread_domain_mismatch"
            )
        result.append(StarterThreadSpec(title=title, domain=team_domain))
    return tuple(result)


def _spec_payload(specs: tuple[StarterThreadSpec, ...]) -> list[dict[str, str]]:
    return [{"title": spec.title, "domain": spec.domain or ""} for spec in specs]


def _fingerprint(team_id: UUID, specs: tuple[StarterThreadSpec, ...]) -> str:
    semantic: dict[str, object] = {
        "team_id": str(team_id),
        "starter_threads": _spec_payload(specs),
    }
    return _sha256(_canonical_json(semantic))


def _task_id(team_id: UUID, idempotency_key: str) -> UUID:
    return uuid5(_TASK_ID_NAMESPACE, f"{team_id}:{idempotency_key}")


def _thread_ids(
    team_id: UUID, task_id: UUID, specs: tuple[StarterThreadSpec, ...]
) -> tuple[UUID, ...]:
    return tuple(
        uuid5(
            _STARTER_THREAD_ID_NAMESPACE,
            f"{team_id}:{task_id}:{spec.title.casefold()}",
        )
        for spec in specs
    )


def _lock_team(coordinator: CanonicalLockCoordinator, team_id: UUID) -> Team:
    try:
        return coordinator.lock_team(team_id)
    except LockAcquisitionError as error:
        raise ActivateTeamValidationError("team_not_found") from error


def _team_domain(team: Team) -> str:
    if not isinstance(team.domain, str) or not team.domain.strip():
        raise ActivateTeamValidationError("team_domain_invalid")
    return team.domain


def _validate_policy(policy: TeamPolicy) -> None:
    if not isinstance(policy.rules, dict):
        raise ActivateTeamValidationError("invalid_team_policy")
    if "decay" in policy.rules:
        try:
            decay_policy(policy.rules)
        except InvalidPolicyError as error:
            raise ActivateTeamValidationError(str(error)) from error


def _lock_policy(
    session: Session, team_id: UUID, policy_version: int | None = None
) -> TeamPolicy:
    statement = select(TeamPolicy).where(TeamPolicy.team_id == team_id)
    if policy_version is None:
        statement = statement.order_by(TeamPolicy.version.desc()).limit(1)
    else:
        statement = statement.where(TeamPolicy.version == policy_version)
    policy = scalar_with_lock(
        session,
        statement,
        model=TeamPolicy,
        lock_mode=RowLockMode.SHARE,
        test_lock_sql=(
            "SELECT * FROM watch_test_locks.lock_team_policy("
            ":team_id, :version, :latest)"
        ),
        params={
            "team_id": team_id,
            "version": policy_version if policy_version is not None else 0,
            "latest": policy_version is None,
        },
        runtime_lock_sql=(
            "SELECT * FROM watch_runtime_locks.lock_team_policy("
            ":team_id, :version, :latest)"
        ),
    )
    if policy is None:
        raise ActivateTeamValidationError("team_policy_missing")
    _validate_policy(policy)
    if (
        isinstance(policy.version, bool) or not isinstance(policy.version, int)
        or policy.version < 1
    ):
        raise ActivateTeamValidationError("invalid_team_policy")
    return policy


def _load_envelope(session: Session, task: Task) -> _Envelope:
    budget = task.budget
    if (
        task.task_type != TASK_TYPE
        or task.objective_id is not None
        or task.plan_id is not None
        or task.plan_action_id is not None
        or task.signal_id is not None
        or task.identity_version is not None
        or task.allowed_writes != list(ALLOWED_WRITES)
        or not isinstance(budget, dict)
        or budget != TASK_BUDGET
        or type(task.max_attempts) is not int
        or task.max_attempts != MAX_ATTEMPTS
        or isinstance(task.attempt_count, bool)
        or not isinstance(task.attempt_count, int)
        or not 0 <= task.attempt_count <= MAX_ATTEMPTS
        or task.status not in {"pending", "running", "done", "failed"}
        or (task.status in {"running", "done", "failed"} and task.attempt_count < 1)
        or (task.completed_at is not None and task.status != "done")
        or (task.status == "done" and task.completed_at is None)
        or isinstance(task.policy_version, bool)
        or not isinstance(task.policy_version, int)
        or task.policy_version < 1
    ):
        raise ActivateTeamValidationError("activate_team_task_shape_invalid")
    events = list(
        session.scalars(
            select(Event).where(
                Event.task_id == task.id, Event.type == REQUEST_EVENT_TYPE
            )
        )
    )
    if len(events) != 1 or not isinstance(events[0].payload, dict):
        raise ActivateTeamValidationError("activate_team_request_event_invalid")
    event = events[0]
    payload = event.payload
    if (
        set(payload) != _REQUEST_KEYS
        or type(payload.get("schema_version")) is not int
        or payload.get("schema_version") != 1
        or payload.get("task_id") != str(task.id)
        or payload.get("team_id") != str(task.team_id)
        or type(payload.get("policy_version")) is not int
        or payload.get("policy_version") != task.policy_version
    ):
        raise ActivateTeamValidationError("activate_team_request_event_invalid")

    key = _idempotency_key(payload.get("idempotency_key"))
    if task.id != _task_id(task.team_id, key):
        raise ActivateTeamValidationError("activate_team_task_id_mismatch")
    if payload.get("idempotency_key_hash") != _sha256(key.encode("utf-8")):
        raise ActivateTeamValidationError("activate_team_idempotency_hash_mismatch")
    operator_id = payload.get("operator_id")
    if not isinstance(operator_id, str) or not operator_id or len(operator_id) > 128:
        raise ActivateTeamValidationError("activate_team_operator_identity_invalid")
    try:
        actor = json.loads(operator_id)
        if not isinstance(actor, dict) or set(actor) != {"iss", "sub"}:
            raise ValueError("operator_identity_shape_invalid")
        canonical_actor = canonical_operator_identity(actor["iss"], actor["sub"])
    except (TypeError, ValueError, KeyError) as error:
        raise ActivateTeamValidationError(
            "activate_team_operator_identity_invalid"
        ) from error
    if canonical_actor != operator_id:
        raise ActivateTeamValidationError("activate_team_operator_identity_invalid")

    raw_specs = payload.get("starter_threads")
    if not isinstance(raw_specs, list) or len(raw_specs) > MAX_STARTER_THREADS:
        raise ActivateTeamValidationError("activate_team_request_event_invalid")
    specs: list[StarterThreadSpec] = []
    seen: set[str] = set()
    for item in raw_specs:
        if not isinstance(item, dict) or set(item) != {"title", "domain"}:
            raise ActivateTeamValidationError("activate_team_request_event_invalid")
        title, domain = item.get("title"), item.get("domain")
        if (
            not isinstance(title, str) or not title or title != title.strip()
            or len(title) > MAX_THREAD_TITLE_LENGTH
            or not isinstance(domain, str) or not domain or domain != domain.strip()
        ):
            raise ActivateTeamValidationError("activate_team_request_event_invalid")
        if title.casefold() in seen:
            raise ActivateTeamValidationError("activate_team_duplicate_thread_title")
        seen.add(title.casefold())
        specs.append(StarterThreadSpec(title, domain))
    canonical_specs = tuple(specs)
    fingerprint = payload.get("request_fingerprint")
    if (
        not isinstance(fingerprint, str)
        or fingerprint != _fingerprint(task.team_id, canonical_specs)
    ):
        raise ActivateTeamValidationError(
            "activate_team_request_fingerprint_invalid"
        )
    return _Envelope(
        request_event_id=event.id,
        operator_id=operator_id,
        request_fingerprint=fingerprint,
        starter_threads=canonical_specs,
    )


def _validate_envelope_domain(
    session: Session, team_id: UUID, envelope: _Envelope
) -> None:
    domain = session.scalar(select(Team.domain).where(Team.id == team_id))
    if not isinstance(domain, str) or not domain.strip():
        raise ActivateTeamValidationError("team_domain_invalid")
    if any(spec.domain != domain for spec in envelope.starter_threads):
        raise ActivateTeamValidationError("activate_team_thread_domain_mismatch")


def validate_activate_team_task_request(
    session: Session, task: Task
) -> _Envelope:
    """Validate the immutable activation Task envelope and request Event."""
    envelope = _load_envelope(session, task)
    _validate_envelope_domain(session, task.team_id, envelope)
    return envelope


def _request_payload(
    task_id: UUID,
    team_id: UUID,
    policy_version: int,
    operator_id: str,
    key: str,
    fingerprint: str,
    specs: tuple[StarterThreadSpec, ...],
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "task_id": str(task_id),
        "team_id": str(team_id),
        "policy_version": policy_version,
        "operator_id": operator_id,
        "idempotency_key": key,
        "idempotency_key_hash": _sha256(key.encode("utf-8")),
        "request_fingerprint": fingerprint,
        "starter_threads": _spec_payload(specs),
    }


def _creation_result(
    outcome: Literal["created", "replayed"],
    task: Task,
    envelope: _Envelope,
) -> ActivateTeamTaskCreationResult:
    return ActivateTeamTaskCreationResult(
        outcome, task.id, task.team_id, task.policy_version,
        envelope.request_event_id, envelope.request_fingerprint,
    )


def create_activate_team_task(
    session_factory: sessionmaker[Session],
    *,
    principal: object,
    request: ActivateTeamRequest,
) -> ActivateTeamTaskCreationResult:
    """Create or replay one canonical Operator-authorized activation Task."""
    if not isinstance(request, ActivateTeamRequest):
        raise ActivateTeamValidationError("activate_team_request_invalid")
    key = _idempotency_key(request.idempotency_key)
    if not isinstance(request.team_id, UUID):
        raise ActivateTeamValidationError("activate_team_team_id_invalid")
    operator_id = _operator_context(principal, request.team_id)
    task_id = _task_id(request.team_id, key)

    for _ in range(3):
        try:
            with session_factory.begin() as session:
                _require_read_committed(session)
                coordinator = CanonicalLockCoordinator(session)
                existing = session.scalar(select(Task).where(Task.id == task_id))
                if existing is not None:
                    task = coordinator.lock_task(task_id)
                    team = _lock_team(coordinator, request.team_id)
                    specs = _normalize_specs(
                        request.starter_threads, _team_domain(team)
                    )
                    envelope = _load_envelope(session, task)
                    _validate_envelope_domain(session, request.team_id, envelope)
                    if envelope.request_fingerprint != _fingerprint(
                        request.team_id, specs
                    ):
                        raise ActivateTeamConflictError(
                            "activate_team_request_conflict"
                        )
                    return _creation_result("replayed", task, envelope)

                team = _lock_team(coordinator, request.team_id)
                if session.scalar(select(Task.id).where(Task.id == task_id)):
                    raise _RetryCreation()
                if team.status != "configuring":
                    raise ActivateTeamValidationError("team_not_configuring")
                specs = _normalize_specs(request.starter_threads, _team_domain(team))
                policy = _lock_policy(session, team.id)
                thread_ids = _thread_ids(team.id, task_id, specs)
                if thread_ids and session.scalar(
                    select(Thread.id).where(Thread.id.in_(thread_ids)).limit(1)
                ):
                    raise ActivateTeamConflictError(
                        "activate_team_starter_thread_conflict"
                    )
                fingerprint = _fingerprint(team.id, specs)
                event_id = uuid4()
                inserted_id = insert_activate_team_task(
                    session,
                    task_id=task_id,
                    team_id=team.id,
                    policy_version=policy.version,
                    request_event_id=event_id,
                    event_payload=_request_payload(
                        task_id, team.id, policy.version, operator_id, key,
                        fingerprint, specs,
                    ),
                )
                if inserted_id is None:
                    raise _RetryCreation()
                inserted_task = session.get(Task, inserted_id)
                if inserted_task is None:
                    raise ActivateTeamValidationError(
                        "activate_team_task_insert_missing"
                    )
                return _creation_result(
                    "created", inserted_task, _load_envelope(session, inserted_task)
                )
        except _RetryCreation:
            continue
    raise ActivateTeamConflictError("activate_team_creation_race_unresolved")


def _commit_payload(
    task: Task,
    envelope: _Envelope,
    attempt: int,
    revision: int,
    thread_ids: tuple[UUID, ...],
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "task_id": str(task.id),
        "team_id": str(task.team_id),
        "policy_version": task.policy_version,
        "operator_id": envelope.operator_id,
        "request_event_id": str(envelope.request_event_id),
        "attempt_count": attempt,
        "from_status": "configuring",
        "to_status": "active",
        "team_revision": revision,
        "starter_thread_ids": [str(item) for item in thread_ids],
    }


def _result_from_marker(
    session: Session,
    task: Task,
    team: Team,
    envelope: _Envelope,
    marker: Event,
) -> TeamActivationCommitResult:
    payload = marker.payload
    thread_ids = _thread_ids(task.team_id, task.id, envelope.starter_threads)
    revision = payload.get("team_revision") if isinstance(payload, dict) else None
    if (
        marker.type != COMMIT_EVENT_TYPE
        or not isinstance(payload, dict)
        or set(payload) != _COMMIT_KEYS
        or type(payload.get("schema_version")) is not int
        or payload.get("schema_version") != 1
        or payload.get("task_id") != str(task.id)
        or payload.get("team_id") != str(task.team_id)
        or type(payload.get("policy_version")) is not int
        or payload.get("policy_version") != task.policy_version
        or payload.get("operator_id") != envelope.operator_id
        or payload.get("request_event_id") != str(envelope.request_event_id)
        or type(payload.get("attempt_count")) is not int
        or payload.get("attempt_count") != task.attempt_count
        or payload.get("from_status") != "configuring"
        or payload.get("to_status") != "active"
        or isinstance(revision, bool)
        or not isinstance(revision, int)
        or revision < 0
        or payload.get("starter_thread_ids") != [str(item) for item in thread_ids]
        or team.status != "active"
        or isinstance(team.world_memory_revision, bool)
        or not isinstance(team.world_memory_revision, int)
        or team.world_memory_revision < revision
        or marker.created_at.tzinfo is None
        or marker.created_at.utcoffset() is None
    ):
        raise ActivateTeamValidationError("activate_team_commit_event_invalid")
    rows = (
        list(session.scalars(
            select(Thread).where(
                Thread.id.in_(thread_ids), Thread.team_id == team.id
            )
        ))
        if thread_ids else []
    )
    if len(rows) != len(thread_ids):
        raise ActivateTeamValidationError("activate_team_starter_thread_missing")
    by_id = {row.id: row for row in rows}
    for spec, thread_id in zip(envelope.starter_threads, thread_ids):
        row = by_id.get(thread_id)
        if row is None or row.domain != spec.domain or row.title != spec.title:
            raise ActivateTeamValidationError(
                "activate_team_starter_thread_invalid"
            )
    return TeamActivationCommitResult(
        task.id, team.id, task.policy_version, marker.id, revision,
        thread_ids, marker.created_at, True,
    )


class TeamActivationService:
    """Commit the approved Team transition and starter Threads, not Task lifecycle."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def commit(
        self, task_id: UUID, *, attempt: int
    ) -> TeamActivationCommitResult:
        with self._session_factory.begin() as session:
            _require_read_committed(session)
            coordinator = CanonicalLockCoordinator(session)
            try:
                task = coordinator.lock_task(task_id)
            except LockAcquisitionError as error:
                raise ActivateTeamValidationError(
                    "activate_team_task_not_found"
                ) from error
            team = _lock_team(coordinator, task.team_id)
            envelope = _load_envelope(session, task)
            _validate_envelope_domain(session, task.team_id, envelope)
            if (
                task.status != "running"
                or isinstance(attempt, bool)
                or not isinstance(attempt, int)
                or attempt != task.attempt_count
                or task.allowed_writes != list(ALLOWED_WRITES)
                or task.objective_id is not None
                or task.plan_id is not None
                or task.plan_action_id is not None
            ):
                raise ActivateTeamValidationError(
                    "activate_team_task_not_running"
                )
            markers = list(session.scalars(
                select(Event).where(
                    Event.task_id == task.id, Event.type == COMMIT_EVENT_TYPE
                )
            ))
            if len(markers) > 1:
                raise ActivateTeamConflictError(
                    "activate_team_commit_event_duplicate"
                )
            if markers:
                return _result_from_marker(session, task, team, envelope, markers[0])
            if team.status != "configuring":
                raise ActivateTeamValidationError("team_not_configuring")
            _lock_policy(session, team.id, task.policy_version)
            thread_ids = _thread_ids(task.team_id, task.id, envelope.starter_threads)
            if thread_ids and session.scalar(
                select(Thread.id).where(Thread.id.in_(thread_ids)).limit(1)
            ):
                raise ActivateTeamConflictError(
                    "activate_team_starter_thread_conflict"
                )
            committed_at = session.scalar(select(func.clock_timestamp()))
            if not isinstance(committed_at, datetime):
                raise ActivateTeamValidationError(
                    "activate_team_database_clock_unavailable"
                )
            if committed_at.tzinfo is None or committed_at.utcoffset() is None:
                committed_at = committed_at.replace(tzinfo=timezone.utc)
            committed_at = committed_at.astimezone(timezone.utc)
            team.status = "active"
            session.add_all([
                Thread(
                    id=thread_id,
                    team_id=team.id,
                    domain=spec.domain or team.domain,
                    title=spec.title,
                    status="active",
                    created_at=committed_at,
                    last_updated_at=committed_at,
                )
                for spec, thread_id in zip(envelope.starter_threads, thread_ids)
            ])
            revision = (
                coordinator.allocate_world_memory_revision(team.id)
                if thread_ids else team.world_memory_revision
            )
            marker = Event(
                id=uuid4(),
                task_id=task.id,
                type=COMMIT_EVENT_TYPE,
                payload=_commit_payload(
                    task, envelope, attempt, revision, thread_ids
                ),
                created_at=committed_at,
            )
            session.add(marker)
            session.flush()
            return TeamActivationCommitResult(
                task.id, team.id, task.policy_version, marker.id, revision,
                thread_ids, committed_at, False,
            )


def validate_activate_team_terminal(
    session: Session,
    task: Task,
    observation: TerminalObservation,
    *,
    allow_completed: bool = False,
) -> None:
    """Validate a successful TaskRuntime observation against the commit marker."""
    envelope = _load_envelope(session, task)
    _validate_envelope_domain(session, task.team_id, envelope)
    expected_status = "done" if allow_completed else "running"
    if (
        task.status != expected_status
        or observation.task_id != task.id
        or observation.result_category != SUCCESS_RESULT_CATEGORY
        or observation.attempt != task.attempt_count
        or observation.failure_reason is not None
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
        or observation.decay_execution is not None
        or observation.stopped_reason is not None
    ):
        raise ActivateTeamValidationError(
            "activate_team_terminal_task_mismatch"
        )
    team = session.get(Team, task.team_id)
    if team is None:
        raise ActivateTeamValidationError("team_not_found")
    markers = list(session.scalars(
        select(Event).where(
            Event.task_id == task.id, Event.type == COMMIT_EVENT_TYPE
        )
    ))
    if len(markers) != 1:
        raise ActivateTeamValidationError("activate_team_commit_event_missing")
    result = _result_from_marker(session, task, team, envelope, markers[0])
    if observation.observed_at != result.committed_at:
        raise ActivateTeamValidationError(
            "activate_team_terminal_timestamp_mismatch"
        )
