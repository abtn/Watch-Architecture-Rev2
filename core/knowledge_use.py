"""Application-owned, non-mutating claim-level knowledge attribution."""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from core.learning_history import KnowledgeHistoryError, decode_state_snapshot
from core.models import (
    Event,
    KnowledgeItem,
    KnowledgeUseAssessment,
    LearningChange,
    Outcome,
    Task,
    TaskKnowledgeReference,
)
from core.snapshot_store import SnapshotIntegrityError, SnapshotStore

USE_CLASSIFICATIONS = frozenset(
    {
        "qualifying_applied",
        "qualifying_not_applied",
        "non_qualifying",
        "indeterminate",
    }
)
_HASH_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")
_SNAPSHOT_PATTERN = re.compile(r"^snap://sha256/([0-9a-f]{64})$")
_TERMINAL_TASK_STATUSES = frozenset({"done", "failed", "stopped"})


class KnowledgeUseAttributionError(RuntimeError):
    """Base error for rejected claim-level attribution operations."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class KnowledgeUseConflictError(KnowledgeUseAttributionError):
    """Raised when an idempotency identity is reused for different evidence."""


class KnowledgeUseValidationError(KnowledgeUseAttributionError):
    """Raised when attribution evidence or scope fails validation."""


@dataclass(frozen=True)
class TaskKnowledgeReferenceRequest:
    task_id: UUID
    team_id: UUID
    claim_id: str
    claim_text_hash: str
    knowledge_item_id: UUID
    knowledge_item_version: int
    knowledge_item_content_hash: str
    content_hash_scheme: str
    origin_learning_change_id: UUID
    current_learning_change_id: UUID
    chunk_id: UUID
    chunk_hash: str
    context_event_id: UUID | None = None


@dataclass(frozen=True)
class TaskKnowledgeReferenceResult:
    reference_id: UUID
    task_id: UUID
    team_id: UUID
    context_event_id: UUID
    context_snapshot_ref: str
    context_content_hash: str
    claim_id: str
    knowledge_item_id: UUID
    knowledge_item_version: int
    knowledge_item_content_hash: str
    replayed: bool


@dataclass(frozen=True)
class KnowledgeUseAssessmentRequest:
    task_knowledge_reference_id: UUID
    outcome_id: UUID
    team_id: UUID
    assessor_id: str
    idempotency_key: str
    use_classification: str
    rationale: str
    evidence_notes: dict[str, Any]
    task_id: UUID | None = None
    context_event_id: UUID | None = None
    context_snapshot_ref: str | None = None
    context_content_hash: str | None = None
    knowledge_item_id: UUID | None = None
    knowledge_item_version: int | None = None
    knowledge_item_content_hash: str | None = None
    content_hash_scheme: str | None = None
    origin_learning_change_id: UUID | None = None
    current_learning_change_id: UUID | None = None
    chunk_id: UUID | None = None
    chunk_hash: str | None = None
    claim_id: str | None = None
    claim_text_hash: str | None = None


@dataclass(frozen=True)
class KnowledgeUseAssessmentResult:
    assessment_id: UUID
    task_knowledge_reference_id: UUID
    outcome_id: UUID
    team_id: UUID
    use_classification: str
    replayed: bool


@dataclass(frozen=True)
class _VerifiedContext:
    event_id: UUID
    snapshot_ref: str
    content_hash: str
    manifest: dict[str, Any]


def _require_uuid(value: object, reason: str) -> UUID:
    if not isinstance(value, UUID):
        raise KnowledgeUseValidationError(reason)
    return value


def _require_text(value: object, reason: str, maximum: int) -> str:
    if not isinstance(value, str):
        raise KnowledgeUseValidationError(reason)
    normalized = value.strip()
    if not normalized or len(normalized) > maximum:
        raise KnowledgeUseValidationError(reason)
    return normalized


def _require_hash(value: object, reason: str) -> str:
    if not isinstance(value, str) or _HASH_PATTERN.fullmatch(value) is None:
        raise KnowledgeUseValidationError(reason)
    return value


def _require_version(value: object, reason: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise KnowledgeUseValidationError(reason)
    return value


def _require_strict_json(value: object, *, maximum_bytes: int) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise KnowledgeUseValidationError("knowledge_use_evidence_notes_invalid")

    def validate(node: object) -> None:
        if node is None or type(node) in (str, bool, int):
            return
        if isinstance(node, float):
            if not math.isfinite(node):
                raise KnowledgeUseValidationError(
                    "knowledge_use_evidence_notes_invalid"
                )
            return
        if isinstance(node, list):
            for child in node:
                validate(child)
            return
        if isinstance(node, dict):
            if any(not isinstance(key, str) for key in node):
                raise KnowledgeUseValidationError(
                    "knowledge_use_evidence_notes_invalid"
                )
            for child in node.values():
                validate(child)
            return
        raise KnowledgeUseValidationError("knowledge_use_evidence_notes_invalid")

    validate(value)
    try:
        encoded = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as error:
        raise KnowledgeUseValidationError(
            "knowledge_use_evidence_notes_invalid"
        ) from error
    if len(encoded) > maximum_bytes:
        raise KnowledgeUseValidationError(
            "knowledge_use_evidence_notes_oversized"
        )
    return json.loads(encoded)


def _database_timestamp(session: Session) -> datetime:
    timestamp = session.scalar(select(func.clock_timestamp()))
    if not isinstance(timestamp, datetime):
        raise KnowledgeUseValidationError("knowledge_use_database_clock_unavailable")
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return timestamp.astimezone(timezone.utc)


def _read_verified_context(
    snapshot_store: SnapshotStore,
    session: Session,
    task: Task,
    *,
    expected_event_id: UUID | None = None,
) -> _VerifiedContext:
    events = list(
        session.scalars(
            select(Event).where(
                Event.task_id == task.id,
                Event.type == "context_assembled",
            )
        )
    )
    if not events:
        raise KnowledgeUseValidationError("context_event_missing")
    if len(events) != 1:
        raise KnowledgeUseValidationError("context_event_ambiguous")
    event = events[0]
    if expected_event_id is not None and event.id != expected_event_id:
        raise KnowledgeUseValidationError("context_event_mismatch")
    payload = event.payload
    if not isinstance(payload, dict):
        raise KnowledgeUseValidationError("context_manifest_corrupt")
    snapshot_ref = payload.get("snapshot_ref")
    recorded_hash = payload.get("content_hash")
    manifest = payload.get("manifest")
    schema_version = payload.get("schema_version")
    if not isinstance(snapshot_ref, str):
        raise KnowledgeUseValidationError(
            "context_snapshot_integrity_failure"
        )
    match = _SNAPSHOT_PATTERN.fullmatch(snapshot_ref)
    if (
        match is None
        or not isinstance(recorded_hash, str)
        or _HASH_PATTERN.fullmatch(recorded_hash) is None
        or not isinstance(manifest, dict)
        or isinstance(schema_version, bool)
        or not isinstance(schema_version, int)
        or schema_version < 1
        or match.group(1) != recorded_hash.removeprefix("sha256:")
    ):
        raise KnowledgeUseValidationError("context_snapshot_integrity_failure")
    try:
        stored_bytes = snapshot_store.read(snapshot_ref)
        actual_hash = "sha256:" + hashlib.sha256(stored_bytes).hexdigest()
        document = json.loads(stored_bytes)
    except (SnapshotIntegrityError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise KnowledgeUseValidationError(
            "context_snapshot_integrity_failure"
        ) from error
    if (
        actual_hash != recorded_hash
        or not isinstance(document, dict)
        or document.get("manifest") != manifest
        or manifest.get("task_id") != str(task.id)
        or manifest.get("team_id") != str(task.team_id)
        or payload
        != {
            "schema_version": payload.get("schema_version"),
            "snapshot_ref": snapshot_ref,
            "content_hash": recorded_hash,
            "manifest": manifest,
        }
    ):
        raise KnowledgeUseValidationError("context_snapshot_integrity_failure")
    if not isinstance(manifest.get("selected"), list):
        raise KnowledgeUseValidationError("context_manifest_corrupt")
    return _VerifiedContext(
        event_id=event.id,
        snapshot_ref=snapshot_ref,
        content_hash=recorded_hash,
        manifest=manifest,
    )


def _manifest_entry(
    context: _VerifiedContext,
    *,
    knowledge_item_id: UUID,
    knowledge_item_version: int,
    knowledge_item_content_hash: str,
    content_hash_scheme: str,
    origin_learning_change_id: UUID,
    current_learning_change_id: UUID,
    chunk_id: UUID,
    chunk_hash: str,
) -> None:
    selected = context.manifest.get("selected")
    if not isinstance(selected, list):
        raise KnowledgeUseValidationError("context_manifest_corrupt")
    candidates = [
        entry
        for entry in selected
        if isinstance(entry, dict)
        and entry.get("logical_core") == "team_experience"
        and entry.get("knowledge_item_id") == str(knowledge_item_id)
    ]
    if not candidates:
        raise KnowledgeUseValidationError(
            "knowledge_item_not_in_context_manifest"
        )
    expected = {
        "knowledge_item_version": knowledge_item_version,
        "knowledge_item_content_hash": knowledge_item_content_hash,
        "content_hash_scheme": content_hash_scheme,
        "origin_learning_change_id": str(origin_learning_change_id),
        "current_learning_change_id": str(current_learning_change_id),
        "chunk_id": str(chunk_id),
        "chunk_hash": chunk_hash,
    }
    if not any(
        all(entry.get(key) == value for key, value in expected.items())
        for entry in candidates
    ):
        raise KnowledgeUseValidationError(
            "knowledge_item_version_or_provenance_mismatch"
        )


def _validate_accepted_change(
    change: LearningChange | None,
    *,
    team_id: UUID,
    item_id: UUID,
    origin: bool,
) -> None:
    if (
        change is None
        or change.team_id != team_id
        or change.status != "accepted"
        or change.target_kind != "knowledge_item"
    ):
        raise KnowledgeUseValidationError(
            "knowledge_item_version_or_provenance_mismatch"
        )
    if origin and change.operation != "create":
        raise KnowledgeUseValidationError(
            "knowledge_item_version_or_provenance_mismatch"
        )
    if change.operation == "create":
        committed_state = change.committed_state
        if change.target_id is not None or not isinstance(committed_state, dict):
            raise KnowledgeUseValidationError(
                "knowledge_item_version_or_provenance_mismatch"
            )
        try:
            state, _ = decode_state_snapshot(
                committed_state,
                learning_change_id=change.id,
                operation=change.operation,
                allow_legacy_root=True,
            )
        except KnowledgeHistoryError as error:
            raise KnowledgeUseValidationError(
                "knowledge_item_version_or_provenance_mismatch"
            ) from error
        if (
            state.get("id") != str(item_id)
            or state.get("team_id") != str(team_id)
        ):
            raise KnowledgeUseValidationError(
                "knowledge_item_version_or_provenance_mismatch"
            )
    elif change.target_id != item_id:
        raise KnowledgeUseValidationError(
            "knowledge_item_version_or_provenance_mismatch"
        )


def _validate_item_ownership(
    session: Session,
    *,
    team_id: UUID,
    knowledge_item_id: UUID,
    origin_learning_change_id: UUID,
    current_learning_change_id: UUID,
) -> None:
    item = session.get(KnowledgeItem, knowledge_item_id)
    if (
        item is None
        or item.team_id != team_id
        or item.origin_learning_change_id != origin_learning_change_id
    ):
        raise KnowledgeUseValidationError(
            "knowledge_item_version_or_provenance_mismatch"
        )
    origin = session.get(LearningChange, origin_learning_change_id)
    current = session.get(LearningChange, current_learning_change_id)
    _validate_accepted_change(
        origin, team_id=team_id, item_id=knowledge_item_id, origin=True
    )
    _validate_accepted_change(
        current, team_id=team_id, item_id=knowledge_item_id, origin=False
    )


def _reference_values(
    reference: TaskKnowledgeReference,
) -> dict[str, Any]:
    return {
        "team_id": reference.team_id,
        "task_id": reference.task_id,
        "context_event_id": reference.context_event_id,
        "context_snapshot_ref": reference.context_snapshot_ref,
        "context_content_hash": reference.context_content_hash,
        "claim_id": reference.claim_id,
        "claim_text_hash": reference.claim_text_hash,
        "knowledge_item_id": reference.knowledge_item_id,
        "knowledge_item_version": reference.knowledge_item_version,
        "knowledge_item_content_hash": reference.knowledge_item_content_hash,
        "content_hash_scheme": reference.content_hash_scheme,
        "origin_learning_change_id": reference.origin_learning_change_id,
        "current_learning_change_id": reference.current_learning_change_id,
        "chunk_id": reference.chunk_id,
        "chunk_hash": reference.chunk_hash,
    }


def _reference_result(
    reference: TaskKnowledgeReference, *, replayed: bool
) -> TaskKnowledgeReferenceResult:
    return TaskKnowledgeReferenceResult(
        reference_id=reference.id,
        task_id=reference.task_id,
        team_id=reference.team_id,
        context_event_id=reference.context_event_id,
        context_snapshot_ref=reference.context_snapshot_ref,
        context_content_hash=reference.context_content_hash,
        claim_id=reference.claim_id,
        knowledge_item_id=reference.knowledge_item_id,
        knowledge_item_version=reference.knowledge_item_version,
        knowledge_item_content_hash=reference.knowledge_item_content_hash,
        replayed=replayed,
    )


def _assert_assessment_request_matches_reference(
    request: KnowledgeUseAssessmentRequest,
    reference: TaskKnowledgeReference,
) -> None:
    asserted = {
        "task_id": request.task_id,
        "context_event_id": request.context_event_id,
        "context_snapshot_ref": request.context_snapshot_ref,
        "context_content_hash": request.context_content_hash,
        "knowledge_item_id": request.knowledge_item_id,
        "knowledge_item_version": request.knowledge_item_version,
        "knowledge_item_content_hash": request.knowledge_item_content_hash,
        "content_hash_scheme": request.content_hash_scheme,
        "origin_learning_change_id": request.origin_learning_change_id,
        "current_learning_change_id": request.current_learning_change_id,
        "chunk_id": request.chunk_id,
        "chunk_hash": request.chunk_hash,
        "claim_id": request.claim_id,
        "claim_text_hash": request.claim_text_hash,
    }
    actual = _reference_values(reference)
    for field, value in asserted.items():
        if value is not None and value != actual[field]:
            raise KnowledgeUseValidationError(
                "knowledge_use_reference_binding_mismatch"
            )


def _validate_reference_snapshot(
    snapshot_store: SnapshotStore,
    session: Session,
    task: Task,
    reference: TaskKnowledgeReference,
) -> None:
    context = _read_verified_context(
        snapshot_store,
        session,
        task,
        expected_event_id=reference.context_event_id,
    )
    if (
        context.snapshot_ref != reference.context_snapshot_ref
        or context.content_hash != reference.context_content_hash
    ):
        raise KnowledgeUseValidationError(
            "knowledge_use_reference_binding_mismatch"
        )
    try:
        _manifest_entry(
            context,
            knowledge_item_id=reference.knowledge_item_id,
            knowledge_item_version=reference.knowledge_item_version,
            knowledge_item_content_hash=reference.knowledge_item_content_hash,
            content_hash_scheme=reference.content_hash_scheme,
            origin_learning_change_id=reference.origin_learning_change_id,
            current_learning_change_id=reference.current_learning_change_id,
            chunk_id=reference.chunk_id,
            chunk_hash=reference.chunk_hash,
        )
    except KnowledgeUseValidationError as error:
        raise KnowledgeUseValidationError(
            "knowledge_use_reference_binding_mismatch"
        ) from error
    _validate_item_ownership(
        session,
        team_id=reference.team_id,
        knowledge_item_id=reference.knowledge_item_id,
        origin_learning_change_id=reference.origin_learning_change_id,
        current_learning_change_id=reference.current_learning_change_id,
    )


class KnowledgeUseAttributionService:
    """Write only immutable TaskKnowledgeReference and KnowledgeUseAssessment rows."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        snapshot_store: SnapshotStore,
    ) -> None:
        self._session_factory = session_factory
        self._snapshot_store = snapshot_store

    def record_task_knowledge_reference(
        self, request: TaskKnowledgeReferenceRequest
    ) -> TaskKnowledgeReferenceResult:
        if not isinstance(request, TaskKnowledgeReferenceRequest):
            raise KnowledgeUseValidationError(
                "task_knowledge_reference_request_invalid"
            )
        task_id = _require_uuid(request.task_id, "task_knowledge_reference_task_id")
        team_id = _require_uuid(request.team_id, "task_knowledge_reference_team_id")
        item_id = _require_uuid(
            request.knowledge_item_id, "task_knowledge_reference_item_id"
        )
        origin_id = _require_uuid(
            request.origin_learning_change_id,
            "task_knowledge_reference_origin_change_id",
        )
        current_id = _require_uuid(
            request.current_learning_change_id,
            "task_knowledge_reference_current_change_id",
        )
        chunk_id = _require_uuid(request.chunk_id, "task_knowledge_reference_chunk_id")
        claim_id = _require_text(request.claim_id, "claim_id_invalid", 128)
        claim_text_hash = _require_hash(
            request.claim_text_hash, "claim_text_hash_invalid"
        )
        item_version = _require_version(
            request.knowledge_item_version, "knowledge_item_version_invalid"
        )
        item_hash = _require_hash(
            request.knowledge_item_content_hash,
            "knowledge_item_content_hash_invalid",
        )
        chunk_hash = _require_hash(request.chunk_hash, "chunk_hash_invalid")
        scheme = _require_text(
            request.content_hash_scheme, "content_hash_scheme_invalid", 256
        )
        if request.context_event_id is not None and not isinstance(
            request.context_event_id, UUID
        ):
            raise KnowledgeUseValidationError("context_event_id_invalid")

        with self._session_factory.begin() as session:
            task = session.get(Task, task_id)
            if task is None:
                raise KnowledgeUseValidationError("task_not_found")
            if task.team_id != team_id:
                raise KnowledgeUseValidationError("task_team_mismatch")
            context = _read_verified_context(
                self._snapshot_store,
                session,
                task,
                expected_event_id=request.context_event_id,
            )
            _manifest_entry(
                context,
                knowledge_item_id=item_id,
                knowledge_item_version=item_version,
                knowledge_item_content_hash=item_hash,
                content_hash_scheme=scheme,
                origin_learning_change_id=origin_id,
                current_learning_change_id=current_id,
                chunk_id=chunk_id,
                chunk_hash=chunk_hash,
            )
            _validate_item_ownership(
                session,
                team_id=team_id,
                knowledge_item_id=item_id,
                origin_learning_change_id=origin_id,
                current_learning_change_id=current_id,
            )
            values: dict[str, Any] = {
                "id": uuid4(),
                "team_id": team_id,
                "task_id": task_id,
                "context_event_id": context.event_id,
                "context_snapshot_ref": context.snapshot_ref,
                "context_content_hash": context.content_hash,
                "claim_id": claim_id,
                "claim_text_hash": claim_text_hash,
                "knowledge_item_id": item_id,
                "knowledge_item_version": item_version,
                "knowledge_item_content_hash": item_hash,
                "content_hash_scheme": scheme,
                "origin_learning_change_id": origin_id,
                "current_learning_change_id": current_id,
                "chunk_id": chunk_id,
                "chunk_hash": chunk_hash,
                "created_at": _database_timestamp(session),
            }
            inserted_id = session.scalar(
                pg_insert(TaskKnowledgeReference)
                .values(**values)
                .on_conflict_do_nothing(
                    index_elements=[
                        TaskKnowledgeReference.task_id,
                        TaskKnowledgeReference.claim_id,
                        TaskKnowledgeReference.knowledge_item_id,
                    ]
                )
                .returning(TaskKnowledgeReference.id)
            )
            if inserted_id is not None:
                reference = session.get(TaskKnowledgeReference, inserted_id)
                if reference is None:
                    raise KnowledgeUseValidationError(
                        "task_knowledge_reference_insert_missing"
                    )
                return _reference_result(reference, replayed=False)

            existing = session.scalar(
                select(TaskKnowledgeReference).where(
                    TaskKnowledgeReference.task_id == task_id,
                    TaskKnowledgeReference.claim_id == claim_id,
                    TaskKnowledgeReference.knowledge_item_id == item_id,
                )
            )
            if existing is None or any(
                getattr(existing, field) != value
                for field, value in values.items()
                if field not in {"id", "created_at"}
            ):
                raise KnowledgeUseConflictError(
                    "task_knowledge_reference_conflict"
                )
            return _reference_result(existing, replayed=True)

    def record_knowledge_use_assessment(
        self, request: KnowledgeUseAssessmentRequest
    ) -> KnowledgeUseAssessmentResult:
        if not isinstance(request, KnowledgeUseAssessmentRequest):
            raise KnowledgeUseValidationError(
                "knowledge_use_assessment_request_invalid"
            )
        reference_id = _require_uuid(
            request.task_knowledge_reference_id,
            "knowledge_use_reference_id_invalid",
        )
        outcome_id = _require_uuid(
            request.outcome_id, "knowledge_use_outcome_id_invalid"
        )
        team_id = _require_uuid(request.team_id, "knowledge_use_team_id_invalid")
        assessor_id = _require_text(request.assessor_id, "assessor_id_invalid", 128)
        idempotency_key = _require_text(
            request.idempotency_key, "idempotency_key_invalid", 128
        )
        if (
            not isinstance(request.use_classification, str)
            or request.use_classification not in USE_CLASSIFICATIONS
        ):
            raise KnowledgeUseValidationError(
                "knowledge_use_classification_invalid"
            )
        rationale = _require_text(request.rationale, "rationale_invalid", 4000)
        evidence_notes = _require_strict_json(
            request.evidence_notes, maximum_bytes=8000
        )
        if request.task_id is not None and not isinstance(request.task_id, UUID):
            raise KnowledgeUseValidationError("knowledge_use_task_id_invalid")

        with self._session_factory.begin() as session:
            reference = session.get(TaskKnowledgeReference, reference_id)
            if reference is None or reference.team_id != team_id:
                raise KnowledgeUseValidationError(
                    "knowledge_use_reference_not_found"
                )
            _assert_assessment_request_matches_reference(request, reference)
            task = session.get(Task, reference.task_id)
            if task is None or task.team_id != team_id:
                raise KnowledgeUseValidationError("knowledge_use_task_not_found")
            if task.status not in _TERMINAL_TASK_STATUSES:
                raise KnowledgeUseValidationError("knowledge_use_task_not_terminal")
            outcome = session.get(Outcome, outcome_id)
            if (
                outcome is None
                or outcome.team_id != team_id
                or outcome.outcome_type != "task_execution"
                or outcome.subject_kind != "task"
                or outcome.subject_id != task.id
                or outcome.recorded_by_task_id != task.id
            ):
                raise KnowledgeUseValidationError("knowledge_use_outcome_mismatch")
            _validate_reference_snapshot(
                self._snapshot_store, session, task, reference
            )
            values: dict[str, Any] = {
                "id": uuid4(),
                "team_id": team_id,
                "task_id": task.id,
                "outcome_id": outcome.id,
                "task_knowledge_reference_id": reference.id,
                "context_event_id": reference.context_event_id,
                "context_snapshot_ref": reference.context_snapshot_ref,
                "context_content_hash": reference.context_content_hash,
                "knowledge_item_id": reference.knowledge_item_id,
                "knowledge_item_version": reference.knowledge_item_version,
                "knowledge_item_content_hash": reference.knowledge_item_content_hash,
                "content_hash_scheme": reference.content_hash_scheme,
                "origin_learning_change_id": reference.origin_learning_change_id,
                "current_learning_change_id": reference.current_learning_change_id,
                "assessor_id": assessor_id,
                "idempotency_key": idempotency_key,
                "use_classification": request.use_classification,
                "rationale": rationale,
                "evidence_notes": evidence_notes,
                "created_at": _database_timestamp(session),
            }
            inserted_id = session.scalar(
                pg_insert(KnowledgeUseAssessment)
                .values(**values)
                .on_conflict_do_nothing(
                    index_elements=[
                        KnowledgeUseAssessment.task_knowledge_reference_id,
                        KnowledgeUseAssessment.outcome_id,
                        KnowledgeUseAssessment.idempotency_key,
                    ]
                )
                .returning(KnowledgeUseAssessment.id)
            )
            if inserted_id is not None:
                assessment = session.get(KnowledgeUseAssessment, inserted_id)
                if assessment is None:
                    raise KnowledgeUseValidationError(
                        "knowledge_use_assessment_insert_missing"
                    )
                return KnowledgeUseAssessmentResult(
                    assessment_id=assessment.id,
                    task_knowledge_reference_id=assessment.task_knowledge_reference_id,
                    outcome_id=assessment.outcome_id,
                    team_id=assessment.team_id,
                    use_classification=assessment.use_classification,
                    replayed=False,
                )

            existing = session.scalar(
                select(KnowledgeUseAssessment).where(
                    KnowledgeUseAssessment.task_knowledge_reference_id == reference.id,
                    KnowledgeUseAssessment.outcome_id == outcome.id,
                    KnowledgeUseAssessment.idempotency_key == idempotency_key,
                )
            )
            if existing is None or any(
                getattr(existing, field) != value
                for field, value in values.items()
                if field not in {"id", "created_at"}
            ):
                raise KnowledgeUseConflictError(
                    "knowledge_use_assessment_conflict"
                )
            return KnowledgeUseAssessmentResult(
                assessment_id=existing.id,
                task_knowledge_reference_id=existing.task_knowledge_reference_id,
                outcome_id=existing.outcome_id,
                team_id=existing.team_id,
                use_classification=existing.use_classification,
                replayed=True,
            )
