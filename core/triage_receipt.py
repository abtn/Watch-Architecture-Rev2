"""D4.2 deterministic assessment and durable receipt transaction."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from core.database_locking import (
    CanonicalLockCoordinator,
    LockAcquisitionError,
    LockOrderViolation,
    RowLockMode,
    scalar_with_lock,
)
from core.knowledge_index import CHUNKING_VERSION
from core.models import (
    Event,
    EvidenceLink,
    Hypothesis,
    KnowledgeChunk,
    Signal,
    Task,
    Team,
    TeamCanonicalSignal,
    TeamPolicy,
    Thread,
)
from core.triage_creation import (
    TriageSignalMatchingPins,
    build_request_fingerprint,
    canonical_json,
    is_canonical_as_of,
    is_canonical_uuid,
    is_sha256,
    matching_pins_hash,
    matching_pins_payload,
    request_event_payload_keys,
    request_event_type,
)
from core.triage_identity import (
    TRIAGE_IDENTITY_VERSION,
    TRIAGE_TASK_TYPE,
    canonical_triage_task_id,
)
from core.triage_matcher import (
    MATCHER_PARAMETERS,
    MAX_CANDIDATE_THREADS,
    MAX_CHUNKS_PER_SIGNAL,
    MAX_EVIDENCE_SIGNALS_PER_THREAD,
    MAX_EVIDENCE_SIGNALS_TOTAL,
    MAX_RECEIPT_PAYLOAD_BYTES,
    MINIMUM_SCORE_THRESHOLD,
    TRIAGE_CHUNKING_VERSION,
    TRIAGE_MATCHER_ID,
    TRIAGE_MATCHER_VERSION,
    WINNER_MARGIN,
    TriageMatcherInputError,
    assessment_fingerprint,
    candidate_profile_fingerprint,
    cosine_similarity_decimal,
    signal_projection_fingerprint,
    vector_fingerprint,
)

_RECEIPT_EVENT_TYPE = "triage_signal_assessed"
_RECEIPT_SCHEMA_VERSION = 1
_RECEIPT_KEYS = frozenset(
    {
        "schema_version",
        "assessment_kind",
        "task_id",
        "team_id",
        "signal_id",
        "signal_snapshot_ref",
        "signal_content_hash",
        "request_fingerprint",
        "matcher_id",
        "matcher_version",
        "embedding_space_key",
        "chunking_version",
        "matcher_parameters",
        "task_as_of",
        "task_team_revision_watermark",
        "assessment_team_revision",
        "candidate_profile_fingerprint",
        "candidate_profiles",
        "candidate_profile_complete",
        "signal_projection_fingerprint",
        "signal_projection",
        "signal_projection_complete",
        "consulted_signal_ids",
        "candidate_scores",
        "candidate_scan",
        "selected_result",
        "assessment_fingerprint",
    }
)
_TRIAGE_BUDGET = {
    "max_tool_calls": 0,
    "max_cost_usd": 0.0,
    "deadline_seconds": 60,
}


class TriageReceiptError(RuntimeError):
    """The durable triage assessment protocol cannot safely continue."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class TriageReceiptCorrupt(TriageReceiptError):
    """Persisted Task, request, evidence, or receipt data is inconsistent."""


class TriageIncomingProjectionUnavailable(TriageReceiptError):
    """The pinned incoming Signal projection is missing after admission."""


@dataclass(frozen=True)
class TriageAssessmentResult:
    """Immutable result of a caller-owned assessment transaction."""

    outcome: Literal["assessed", "replayed", "pins_superseded"]
    task_id: UUID
    event_id: UUID | None
    payload: dict[str, Any] | None
    reason_code: str | None = None

    @property
    def replayed(self) -> bool:
        return self.outcome == "replayed"


@dataclass(frozen=True)
class _Request:
    payload: dict[str, Any]
    pins: TriageSignalMatchingPins
    request_fingerprint: str
    task_as_of: datetime
    team_revision_watermark: int


def _corrupt(reason: str) -> TriageReceiptCorrupt:
    return TriageReceiptCorrupt(reason)


def _require_read_committed(session: Session) -> None:
    if not session.in_transaction():
        raise TriageReceiptError("triage_receipt_requires_active_transaction")
    isolation = session.execute(text("SHOW transaction_isolation")).scalar_one()
    if isolation != "read committed":
        raise TriageReceiptError("triage_receipt_requires_read_committed")


def _parse_task_as_of(value: str) -> datetime:
    if not is_canonical_as_of(value):
        raise _corrupt("triage_request_as_of_invalid")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(
        tzinfo=timezone.utc
    )


def _validate_task(task: Task, task_id: UUID, attempt: int) -> None:
    if (
        task.id != task_id
        or task.task_type != TRIAGE_TASK_TYPE
        or task.status != "running"
        or type(task.attempt_count) is not int
        or task.attempt_count != attempt
        or type(attempt) is not int
        or attempt <= 0
        or task.signal_id is None
        or task.identity_version != TRIAGE_IDENTITY_VERSION
        or task.allowed_writes != []
        or not isinstance(task.budget, dict)
        or task.budget != _TRIAGE_BUDGET
        or type(task.budget.get("max_tool_calls")) is not int
        or type(task.budget.get("max_cost_usd")) is not float
        or type(task.budget.get("deadline_seconds")) is not int
        or type(task.max_attempts) is not int
        or task.max_attempts != 3
        or task.objective_id is not None
        or task.plan_id is not None
        or task.plan_action_id is not None
        or canonical_triage_task_id(task.team_id, task.signal_id) != task.id
    ):
        raise _corrupt("triage_task_envelope_or_attempt_invalid")
    if type(task.policy_version) is not int or task.policy_version <= 0:
        raise _corrupt("triage_task_policy_version_invalid")


def _validate_request_event(
    session: Session, task: Task
) -> tuple[_Request, Signal]:
    events = list(
        session.scalars(
            select(Event).where(
                Event.task_id == task.id,
                Event.type == request_event_type(),
            )
        )
    )
    if len(events) != 1 or not isinstance(events[0].payload, dict):
        raise _corrupt("triage_request_event_count_or_shape_invalid")

    payload = events[0].payload
    if set(payload) != request_event_payload_keys():
        raise _corrupt("triage_request_event_keys_invalid")
    if type(payload.get("schema_version")) is not int or payload["schema_version"] != 1:
        raise _corrupt("triage_request_event_schema_version_invalid")

    for field, expected in (
        ("task_id", task.id),
        ("team_id", task.team_id),
        ("signal_id", task.signal_id),
    ):
        if not is_canonical_uuid(payload.get(field)) or payload[field] != str(expected):
            raise _corrupt(f"triage_request_event_{field}_mismatch")

    signal = session.get(Signal, task.signal_id)
    if signal is None:
        raise _corrupt("triage_request_signal_missing")
    snapshot_ref = payload.get("signal_snapshot_ref")
    content_hash = payload.get("signal_content_hash")
    if (
        not isinstance(snapshot_ref, str)
        or not snapshot_ref
        or not is_sha256(content_hash)
        or snapshot_ref != signal.snapshot_ref
        or content_hash != signal.content_hash
    ):
        raise _corrupt("triage_request_signal_snapshot_mismatch")

    as_of_value = payload.get("as_of")
    if not isinstance(as_of_value, str):
        raise _corrupt("triage_request_as_of_invalid")
    task_as_of = _parse_task_as_of(as_of_value)
    watermark = payload.get("team_revision_watermark")
    if isinstance(watermark, bool) or not isinstance(watermark, int) or watermark < 0:
        raise _corrupt("triage_request_team_revision_watermark_invalid")
    policy_version = payload.get("policy_version")
    if (
        type(policy_version) is not int
        or policy_version <= 0
        or policy_version != task.policy_version
    ):
        raise _corrupt("triage_request_policy_version_invalid")

    try:
        pins = TriageSignalMatchingPins.model_validate(payload.get("matching_pins"))
    except (ValidationError, TypeError, ValueError) as error:
        raise _corrupt("triage_request_matching_pins_invalid") from error
    if payload.get("matching_pins") != matching_pins_payload(pins):
        raise _corrupt("triage_request_matching_pins_not_canonical")
    if (
        payload.get("matcher_id") != pins.matcher_id
        or payload.get("matcher_version") != pins.matcher_version
        or payload.get("embedding_space_key") != pins.embedding_space_key
        or payload.get("chunking_version") != pins.chunking_version
        or not is_sha256(pins.embedding_space_key)
        or payload.get("matching_pins_hash") != matching_pins_hash(pins)
    ):
        raise _corrupt("triage_request_matching_pins_mismatch")

    principal = payload.get("requested_by_principal")
    if (
        not isinstance(principal, str)
        or not principal.strip()
        or len(principal) > 255
    ):
        raise _corrupt("triage_request_principal_invalid")

    fingerprint = build_request_fingerprint(
        task_id=task.id,
        team_id=task.team_id,
        signal_id=signal.id,
        signal_snapshot_ref=signal.snapshot_ref,
        signal_content_hash=signal.content_hash,
        policy_version=task.policy_version,
        matching_pins=pins,
    )
    if (
        not is_sha256(payload.get("request_fingerprint"))
        or payload["request_fingerprint"] != fingerprint
    ):
        raise _corrupt("triage_request_fingerprint_mismatch")
    return (
        _Request(
            payload=payload,
            pins=pins,
            request_fingerprint=fingerprint,
            task_as_of=task_as_of,
            team_revision_watermark=watermark,
        ),
        signal,
    )


def _validate_receipt_payload(
    payload: object,
    *,
    task: Task,
    signal: Signal,
    request: _Request,
) -> dict[str, Any]:
    if not isinstance(payload, dict) or set(payload) != _RECEIPT_KEYS:
        raise _corrupt("triage_receipt_payload_keys_invalid")
    if (
        type(payload.get("schema_version")) is not int
        or payload["schema_version"] != _RECEIPT_SCHEMA_VERSION
        or payload.get("assessment_kind") != _RECEIPT_EVENT_TYPE
        or payload.get("task_id") != str(task.id)
        or payload.get("team_id") != str(task.team_id)
        or payload.get("signal_id") != str(signal.id)
        or payload.get("signal_snapshot_ref") != signal.snapshot_ref
        or payload.get("signal_content_hash") != signal.content_hash
        or payload.get("request_fingerprint") != request.request_fingerprint
        or payload.get("matcher_id") != request.pins.matcher_id
        or payload.get("matcher_version") != request.pins.matcher_version
        or payload.get("embedding_space_key") != request.pins.embedding_space_key
        or payload.get("chunking_version") != request.pins.chunking_version
        or payload.get("matcher_parameters") != MATCHER_PARAMETERS
        or payload.get("task_as_of") != request.payload.get("as_of")
        or payload.get("task_team_revision_watermark")
        != request.team_revision_watermark
    ):
        raise _corrupt("triage_receipt_request_or_pin_mismatch")

    for field in (
        "candidate_profiles",
        "signal_projection",
        "consulted_signal_ids",
        "candidate_scores",
    ):
        if not isinstance(payload.get(field), list):
            raise _corrupt(f"triage_receipt_{field}_invalid")
    for field in ("candidate_profile_complete", "signal_projection_complete"):
        if type(payload.get(field)) is not bool:
            raise _corrupt(f"triage_receipt_{field}_invalid")
    if not isinstance(payload.get("candidate_scan"), dict):
        raise _corrupt("triage_receipt_candidate_scan_invalid")
    selected = payload.get("selected_result")
    if not isinstance(selected, dict) or set(selected) != {
        "disposition",
        "thread_id",
        "duplicate_of_signal_id",
        "reason_code",
    }:
        raise _corrupt("triage_receipt_selected_result_invalid")
    if selected.get("disposition") not in {"matched", "duplicate", "deferred"}:
        raise _corrupt("triage_receipt_disposition_invalid")
    if (
        selected.get("disposition") == "deferred"
        and selected.get("reason_code") not in {
        "no_eligible_thread",
        "no_compatible_evidence",
        "insufficient_evidence",
        "ambiguous_thread_match",
        "evidence_limit_exceeded",
            "dormant_thread_requires_reactivation",
        }
    ):
        raise _corrupt("triage_receipt_deferred_reason_invalid")
    if selected.get("disposition") == "matched":
        if not is_canonical_uuid(selected.get("thread_id")):
            raise _corrupt("triage_receipt_matched_thread_invalid")
        if (
            selected.get("duplicate_of_signal_id") is not None
            or selected.get("reason_code") is not None
        ):
            raise _corrupt("triage_receipt_matched_selection_invalid")
    elif selected.get("disposition") == "duplicate":
        if not is_canonical_uuid(selected.get("duplicate_of_signal_id")):
            raise _corrupt("triage_receipt_duplicate_signal_invalid")
        if (
            selected.get("thread_id") is not None
            or selected.get("reason_code") is not None
        ):
            raise _corrupt("triage_receipt_duplicate_selection_invalid")
    else:
        if (
            selected.get("thread_id") is not None
            or selected.get("duplicate_of_signal_id") is not None
            or not isinstance(selected.get("reason_code"), str)
        ):
            raise _corrupt("triage_receipt_deferred_selection_invalid")

    team_revision = payload.get("assessment_team_revision")
    if type(team_revision) is not int or team_revision < 0:
        raise _corrupt("triage_receipt_assessment_team_revision_invalid")
    if not is_sha256(payload.get("candidate_profile_fingerprint")):
        raise _corrupt("triage_receipt_candidate_profile_fingerprint_invalid")
    if not is_sha256(payload.get("signal_projection_fingerprint")):
        raise _corrupt("triage_receipt_signal_projection_fingerprint_invalid")

    ids = payload["consulted_signal_ids"]
    if (
        not all(is_canonical_uuid(value) for value in ids)
        or ids != sorted(set(ids))
        or str(signal.id) not in ids
    ):
        raise _corrupt("triage_receipt_consulted_signal_ids_invalid")

    try:
        compacted = (
            payload["candidate_scan"].get("reason")
            == "receipt_payload_bound_exceeded"
        )
        candidate_fingerprint = payload["candidate_profile_fingerprint"]
        projection_fingerprint = payload["signal_projection_fingerprint"]
        if not compacted or payload["candidate_profiles"]:
            computed_profile = candidate_profile_fingerprint(
                payload["candidate_profiles"]
            )
            if computed_profile != candidate_fingerprint:
                raise _corrupt("triage_receipt_candidate_profile_mismatch")
        if not compacted or payload["signal_projection"]:
            computed_projection = signal_projection_fingerprint(
                payload["signal_projection"]
            )
            if computed_projection != projection_fingerprint:
                raise _corrupt("triage_receipt_signal_projection_mismatch")
        expected_assessment_fingerprint = assessment_fingerprint(
            request_fingerprint=request.request_fingerprint,
            embedding_space_key=request.pins.embedding_space_key,
            assessment_team_revision=team_revision,
            candidate_profile_fingerprint_value=candidate_fingerprint,
            signal_projection_fingerprint_value=projection_fingerprint,
            consulted_signal_ids=ids,
            candidate_scores=payload["candidate_scores"],
            selected_result=selected,
            candidate_profile_complete=payload["candidate_profile_complete"],
            signal_projection_complete=payload["signal_projection_complete"],
            candidate_scan=payload["candidate_scan"],
        )
    except (TriageMatcherInputError, TypeError, ValueError) as error:
        raise _corrupt("triage_receipt_fingerprint_preimage_invalid") from error
    if (
        not is_sha256(candidate_fingerprint)
        or not is_sha256(projection_fingerprint)
        or not is_sha256(payload.get("assessment_fingerprint"))
        or expected_assessment_fingerprint != payload["assessment_fingerprint"]
        or len(canonical_json(payload).encode("utf-8")) > MAX_RECEIPT_PAYLOAD_BYTES
    ):
        raise _corrupt("triage_receipt_assessment_fingerprint_mismatch")
    return payload


def _existing_receipt(
    session: Session,
    *,
    task: Task,
    signal: Signal,
    request: _Request,
) -> TriageAssessmentResult | None:
    events = list(
        session.scalars(
            select(Event).where(
                Event.task_id == task.id,
                Event.type == _RECEIPT_EVENT_TYPE,
            )
        )
    )
    if not events:
        return None
    if len(events) != 1:
        raise _corrupt("triage_receipt_event_count_invalid")
    event = events[0]
    payload = _validate_receipt_payload(
        event.payload, task=task, signal=signal, request=request
    )
    return TriageAssessmentResult(
        outcome="replayed",
        task_id=task.id,
        event_id=event.id,
        payload=payload,
    )


def _validate_team_policy(
    session: Session,
    team: Team,
    signal: Signal,
    task: Task,
    request: _Request,
) -> None:
    if team.status != "active":
        raise TriageReceiptError("triage_team_not_active")
    if not isinstance(team.domain, str) or not team.domain.strip():
        raise _corrupt("triage_team_domain_invalid")
    if signal.domain != team.domain:
        raise TriageReceiptError("triage_signal_team_domain_mismatch")

    policy = session.scalar(
        select(TeamPolicy)
        .where(TeamPolicy.team_id == team.id)
        .order_by(TeamPolicy.version.desc())
        .limit(1)
    )
    if policy is None:
        raise TriageReceiptError("triage_team_policy_missing")
    if (
        type(policy.version) is not int
        or policy.version <= 0
        or policy.version != task.policy_version
        or policy.version != request.payload.get("policy_version")
        or type(policy.schema_version) is not int
        or policy.schema_version not in {1, 2}
    ):
        raise TriageReceiptError("triage_team_policy_version_superseded")
    if not isinstance(policy.rules, dict):
        raise _corrupt("triage_team_policy_rules_malformed")
    sources = policy.rules.get("sources")
    if not isinstance(sources, list) or not sources:
        raise _corrupt("triage_team_policy_sources_malformed")
    allowed = False
    for source in sources:
        if not isinstance(source, dict):
            raise _corrupt("triage_team_policy_source_entry_malformed")
        origin_url = source.get("origin_url")
        source_type = source.get("source_type")
        if (
            not isinstance(origin_url, str)
            or not origin_url
            or not isinstance(source_type, str)
            or not source_type
        ):
            raise _corrupt("triage_team_policy_source_entry_malformed")
        if (
            origin_url == signal.origin_url
            and source_type == signal.source_type
        ):
            allowed = True
    if not allowed:
        raise TriageReceiptError("triage_signal_source_not_in_greatest_team_policy")
    if (
        type(team.world_memory_revision) is not int
        or team.world_memory_revision < request.team_revision_watermark
    ):
        raise _corrupt("triage_team_revision_watermark_invalid")


def _require_intake_witness(
    session: Session,
    *,
    team_id: UUID,
    signal: Signal,
    as_of: datetime,
) -> None:
    witness_id = session.scalar(
        select(Event.id)
        .join(Task, Event.task_id == Task.id)
        .where(
            Task.team_id == team_id,
            Task.task_type == "ingest_source",
            Event.type.in_(("signal_ingested", "fetch_no_change")),
            Event.intake_witness_version == 1,
            Event.payload["signal_id"].astext == str(signal.id),
            Event.payload["snapshot_ref"].astext == signal.snapshot_ref,
            Event.payload["content_hash"].astext == signal.content_hash,
            Event.created_at <= as_of,
        )
        .limit(1)
    )
    if witness_id is None:
        raise TriageReceiptCorrupt(
            "triage_signal_same_team_attested_intake_witness_missing"
        )


def _lock_signal(session: Session, signal_id: UUID) -> Signal:
    signal = scalar_with_lock(
        session,
        select(Signal).where(Signal.id == signal_id),
        model=Signal,
        lock_mode=RowLockMode.SHARE,
        test_lock_sql=(
            "SELECT * FROM watch_test_locks.lock_signal_mode(:id, :lock_mode)"
        ),
        params={"id": signal_id, "lock_mode": RowLockMode.SHARE.value},
    )
    if signal is None:
        raise _corrupt("triage_consulted_signal_missing")
    return signal


def _lock_signals(
    session: Session, signal_ids: Sequence[UUID]
) -> dict[UUID, Signal]:
    ordered_ids = sorted(set(signal_ids))
    locked: dict[UUID, Signal] = {}
    for signal_id in ordered_ids:
        locked[signal_id] = _lock_signal(session, signal_id)
    return locked


def _candidate_profile(
    thread: Thread,
    hypotheses: Sequence[Hypothesis],
    links: Sequence[EvidenceLink],
) -> dict[str, Any]:
    return {
        "thread_id": str(thread.id),
        "team_id": str(thread.team_id),
        "domain": thread.domain,
        "status": thread.status,
        "hypotheses": [
            {
                "hypothesis_id": str(hypothesis.id),
                "status": hypothesis.status,
            }
            for hypothesis in sorted(hypotheses, key=lambda value: value.id)
        ],
        "evidence_links": [
            {
                "evidence_link_id": str(link.id),
                "hypothesis_id": str(link.hypothesis_id),
                "signal_id": str(link.signal_id),
                "stance": link.stance,
                "snapshot_ref": link.snapshot_ref,
                "snapshot_hash": link.snapshot_hash,
            }
            for link in sorted(links, key=lambda value: value.id)
        ],
    }


def _projection_chunk(chunk: KnowledgeChunk) -> dict[str, Any]:
    if (
        type(chunk.chunk_index) is not int
        or chunk.chunk_index < 0
        or type(chunk.embedding_dimensions) is not int
        or chunk.embedding_dimensions <= 0
        or not is_sha256(chunk.chunk_hash)
        or chunk.chunking_version != TRIAGE_CHUNKING_VERSION
    ):
        raise _corrupt("triage_knowledge_chunk_metadata_invalid")
    if len(chunk.embedding) != chunk.embedding_dimensions:
        raise _corrupt("triage_knowledge_chunk_dimension_mismatch")
    try:
        fingerprint = vector_fingerprint(chunk.embedding)
    except TriageMatcherInputError as error:
        raise _corrupt(error.reason) from error
    return {
        "chunk_index": chunk.chunk_index,
        "chunk_hash": chunk.chunk_hash,
        "chunking_version": chunk.chunking_version,
        "embedding_space_key": chunk.embedding_space_key,
        "embedding_dimensions": chunk.embedding_dimensions,
        "vector_fingerprint": fingerprint,
    }


def _load_projection(
    session: Session,
    *,
    signal: Signal,
    embedding_space_key: str,
    incoming: bool,
) -> tuple[list[KnowledgeChunk], dict[str, Any]]:
    chunks = list(
        session.scalars(
            select(KnowledgeChunk)
            .where(
                KnowledgeChunk.signal_id == signal.id,
                KnowledgeChunk.embedding_space_key == embedding_space_key,
                KnowledgeChunk.chunking_version == TRIAGE_CHUNKING_VERSION,
            )
            .order_by(KnowledgeChunk.chunk_index)
            .limit(MAX_CHUNKS_PER_SIGNAL + 1)
        )
    )
    if len(chunks) > MAX_CHUNKS_PER_SIGNAL:
        raise TriageReceiptError("triage_evidence_limit_exceeded")
    if incoming and not chunks:
        raise TriageIncomingProjectionUnavailable(
            "triage_incoming_projection_unavailable"
        )

    manifest_chunks: list[dict[str, Any]] = []
    for chunk in chunks:
        if (
            chunk.source_snapshot_ref != signal.snapshot_ref
            or chunk.source_content_hash != signal.content_hash
            or chunk.embedding_space_key != embedding_space_key
            or chunk.chunking_version != TRIAGE_CHUNKING_VERSION
        ):
            raise _corrupt("triage_knowledge_chunk_signal_provenance_mismatch")
        manifest_chunks.append(_projection_chunk(chunk))
    return chunks, {
        "signal_id": str(signal.id),
        "snapshot_ref": signal.snapshot_ref,
        "content_hash": signal.content_hash,
        "chunks": manifest_chunks,
    }


def _deferred(reason_code: str) -> dict[str, Any]:
    return {
        "disposition": "deferred",
        "thread_id": None,
        "duplicate_of_signal_id": None,
        "reason_code": reason_code,
    }


def _best_evidence(
    incoming_chunks: Sequence[KnowledgeChunk],
    evidence_chunks: Sequence[tuple[Signal, KnowledgeChunk, EvidenceLink]],
) -> tuple[Decimal, dict[str, Any]]:
    best_score: Decimal | None = None
    best_payload: dict[str, Any] | None = None
    best_key: tuple[str, int, str, int, str] | None = None
    for evidence_signal, evidence_chunk, evidence_link in evidence_chunks:
        for incoming_chunk in incoming_chunks:
            try:
                score = cosine_similarity_decimal(
                    incoming_chunk.embedding, evidence_chunk.embedding
                )
            except TriageMatcherInputError as error:
                raise _corrupt(error.reason) from error
            tie_key = (
                str(evidence_signal.id),
                evidence_chunk.chunk_index,
                evidence_chunk.chunk_hash,
                incoming_chunk.chunk_index,
                incoming_chunk.chunk_hash,
            )
            if best_score is None or score > best_score or (
                score == best_score and (best_key is None or tie_key < best_key)
            ):
                best_score = score
                best_key = tie_key
                best_payload = {
                    "evidence_link_id": str(evidence_link.id),
                    "evidence_signal_id": str(evidence_signal.id),
                    "evidence_snapshot_ref": evidence_signal.snapshot_ref,
                    "evidence_content_hash": evidence_signal.content_hash,
                    "evidence_stance": evidence_link.stance,
                    "evidence_chunk_index": evidence_chunk.chunk_index,
                    "evidence_chunk_hash": evidence_chunk.chunk_hash,
                    "evidence_chunking_version": evidence_chunk.chunking_version,
                    "evidence_embedding_space_key": evidence_chunk.embedding_space_key,
                    "evidence_embedding_dimensions": (
                        evidence_chunk.embedding_dimensions
                    ),
                    "evidence_vector_fingerprint": vector_fingerprint(
                        evidence_chunk.embedding
                    ),
                    "incoming_signal_id": str(incoming_chunk.signal_id),
                    "incoming_snapshot_ref": evidence_signal.snapshot_ref
                    if incoming_chunk.signal_id == evidence_signal.id
                    else None,
                    "incoming_chunk_index": incoming_chunk.chunk_index,
                    "incoming_chunk_hash": incoming_chunk.chunk_hash,
                    "incoming_chunking_version": incoming_chunk.chunking_version,
                    "incoming_embedding_space_key": incoming_chunk.embedding_space_key,
                    "incoming_embedding_dimensions": (
                        incoming_chunk.embedding_dimensions
                    ),
                    "incoming_vector_fingerprint": vector_fingerprint(
                        incoming_chunk.embedding
                    ),
                }
    if best_score is None or best_payload is None:
        raise ValueError("triage_best_evidence_missing")
    return best_score, best_payload


def _assessment_payload(
    *,
    task: Task,
    signal: Signal,
    request: _Request,
    assessment_team_revision: int,
    candidate_profiles: list[dict[str, Any]],
    candidate_profile_complete: bool,
    signal_projection: list[dict[str, Any]],
    signal_projection_complete: bool,
    consulted_signal_ids: Sequence[UUID],
    candidate_scores: list[dict[str, Any]],
    candidate_scan: dict[str, Any],
    selected_result: dict[str, Any],
) -> dict[str, Any]:
    profile_fingerprint = candidate_profile_fingerprint(candidate_profiles)
    projection_fingerprint = signal_projection_fingerprint(signal_projection)
    ordered_ids = [str(value) for value in sorted(set(consulted_signal_ids))]
    fingerprint = assessment_fingerprint(
        request_fingerprint=request.request_fingerprint,
        embedding_space_key=request.pins.embedding_space_key,
        assessment_team_revision=assessment_team_revision,
        candidate_profile_fingerprint_value=profile_fingerprint,
        signal_projection_fingerprint_value=projection_fingerprint,
        consulted_signal_ids=ordered_ids,
        candidate_scores=candidate_scores,
        selected_result=selected_result,
        candidate_profile_complete=candidate_profile_complete,
        signal_projection_complete=signal_projection_complete,
        candidate_scan=candidate_scan,
    )
    payload: dict[str, Any] = {
        "schema_version": _RECEIPT_SCHEMA_VERSION,
        "assessment_kind": _RECEIPT_EVENT_TYPE,
        "task_id": str(task.id),
        "team_id": str(task.team_id),
        "signal_id": str(signal.id),
        "signal_snapshot_ref": signal.snapshot_ref,
        "signal_content_hash": signal.content_hash,
        "request_fingerprint": request.request_fingerprint,
        "matcher_id": request.pins.matcher_id,
        "matcher_version": request.pins.matcher_version,
        "embedding_space_key": request.pins.embedding_space_key,
        "chunking_version": request.pins.chunking_version,
        "matcher_parameters": MATCHER_PARAMETERS,
        "task_as_of": request.payload["as_of"],
        "task_team_revision_watermark": request.team_revision_watermark,
        "assessment_team_revision": assessment_team_revision,
        "candidate_profile_fingerprint": profile_fingerprint,
        "candidate_profiles": candidate_profiles,
        "candidate_profile_complete": candidate_profile_complete,
        "signal_projection_fingerprint": projection_fingerprint,
        "signal_projection": signal_projection,
        "signal_projection_complete": signal_projection_complete,
        "consulted_signal_ids": ordered_ids,
        "candidate_scores": candidate_scores,
        "candidate_scan": candidate_scan,
        "selected_result": selected_result,
        "assessment_fingerprint": fingerprint,
    }
    if set(payload) != _RECEIPT_KEYS:
        raise TriageReceiptError("triage_receipt_payload_key_drift")
    return payload


def _compact_oversized_payload(
    payload: dict[str, Any],
    *,
    task: Task,
    signal: Signal,
    request: _Request,
    assessment_team_revision: int,
) -> dict[str, Any]:
    """Fail closed without truncating consulted IDs or semantic fingerprints."""
    selected_result = _deferred("evidence_limit_exceeded")
    candidate_scan = {
        "complete": False,
        "reason": "receipt_payload_bound_exceeded",
    }
    consulted_ids = payload["consulted_signal_ids"]
    profile_fingerprint = payload["candidate_profile_fingerprint"]
    projection_fingerprint = payload["signal_projection_fingerprint"]
    fingerprint = assessment_fingerprint(
        request_fingerprint=request.request_fingerprint,
        embedding_space_key=request.pins.embedding_space_key,
        assessment_team_revision=assessment_team_revision,
        candidate_profile_fingerprint_value=profile_fingerprint,
        signal_projection_fingerprint_value=projection_fingerprint,
        consulted_signal_ids=consulted_ids,
        candidate_scores=[],
        selected_result=selected_result,
        candidate_profile_complete=False,
        signal_projection_complete=False,
        candidate_scan=candidate_scan,
    )
    compact: dict[str, Any] = {
        "schema_version": _RECEIPT_SCHEMA_VERSION,
        "assessment_kind": _RECEIPT_EVENT_TYPE,
        "task_id": str(task.id),
        "team_id": str(task.team_id),
        "signal_id": str(signal.id),
        "signal_snapshot_ref": signal.snapshot_ref,
        "signal_content_hash": signal.content_hash,
        "request_fingerprint": request.request_fingerprint,
        "matcher_id": request.pins.matcher_id,
        "matcher_version": request.pins.matcher_version,
        "embedding_space_key": request.pins.embedding_space_key,
        "chunking_version": request.pins.chunking_version,
        "matcher_parameters": MATCHER_PARAMETERS,
        "task_as_of": request.payload["as_of"],
        "task_team_revision_watermark": request.team_revision_watermark,
        "assessment_team_revision": assessment_team_revision,
        "candidate_profile_fingerprint": profile_fingerprint,
        "candidate_profiles": [],
        "candidate_profile_complete": False,
        "signal_projection_fingerprint": projection_fingerprint,
        "signal_projection": [],
        "signal_projection_complete": False,
        "consulted_signal_ids": consulted_ids,
        "candidate_scores": [],
        "candidate_scan": candidate_scan,
        "selected_result": selected_result,
        "assessment_fingerprint": fingerprint,
    }
    if set(compact) != _RECEIPT_KEYS:
        raise TriageReceiptError("triage_receipt_payload_key_drift")
    if len(canonical_json(compact).encode("utf-8")) > MAX_RECEIPT_PAYLOAD_BYTES:
        raise TriageReceiptError("triage_receipt_payload_bound_unrepresentable")
    return compact


def _insert_receipt(
    session: Session,
    *,
    task: Task,
    signal: Signal,
    request: _Request,
    payload: dict[str, Any],
) -> TriageAssessmentResult:
    encoded = canonical_json(payload).encode("utf-8")
    if len(encoded) > MAX_RECEIPT_PAYLOAD_BYTES:
        payload = _compact_oversized_payload(
            payload,
            task=task,
            signal=signal,
            request=request,
            assessment_team_revision=int(payload["assessment_team_revision"]),
        )
    created_at = datetime.now(timezone.utc)
    inserted_id = session.scalar(
        pg_insert(Event)
        .values(
            id=uuid4(),
            task_id=task.id,
            type=_RECEIPT_EVENT_TYPE,
            payload=payload,
            created_at=created_at,
        )
        .on_conflict_do_nothing(
            index_elements=[Event.task_id],
            index_where=text("type = 'triage_signal_assessed'"),
        )
        .returning(Event.id)
    )
    if inserted_id is not None:
        return TriageAssessmentResult(
            outcome="assessed",
            task_id=task.id,
            event_id=inserted_id,
            payload=payload,
        )

    winner = _existing_receipt(
        session, task=task, signal=signal, request=request
    )
    if winner is None:
        raise TriageReceiptError("triage_receipt_conflict_winner_missing")
    if (
        winner.payload is None
        or winner.payload.get("assessment_fingerprint")
        != payload.get("assessment_fingerprint")
    ):
        raise _corrupt("triage_receipt_conflict_winner_assessment_mismatch")
    return winner


def _lock_incoming_for_deferred(
    session: Session, signal_id: UUID
) -> Signal:
    return _lock_signals(session, [signal_id])[signal_id]


def _make_duplicate_receipt(
    session: Session,
    *,
    task: Task,
    team: Team,
    signal: Signal,
    canonical: TeamCanonicalSignal,
    request: _Request,
) -> TriageAssessmentResult:
    signal_ids = sorted({signal.id, canonical.canonical_signal_id})
    locked = _lock_signals(session, signal_ids)
    incoming = locked[signal.id]
    canonical_signal = locked[canonical.canonical_signal_id]
    if (
        incoming.snapshot_ref != signal.snapshot_ref
        or incoming.content_hash != signal.content_hash
    ):
        raise _corrupt("triage_incoming_signal_changed_before_lock")
    for item in (incoming, canonical_signal):
        if item.domain != team.domain or item.content_hash != signal.content_hash:
            raise _corrupt("triage_canonical_duplicate_signal_identity_mismatch")
        _require_intake_witness(
            session,
            team_id=team.id,
            signal=item,
            as_of=request.task_as_of,
        )
    if canonical_signal.id != canonical.canonical_signal_id:
        raise _corrupt("triage_canonical_duplicate_signal_missing")
    payload = _assessment_payload(
        task=task,
        signal=incoming,
        request=request,
        assessment_team_revision=team.world_memory_revision,
        candidate_profiles=[],
        candidate_profile_complete=True,
        signal_projection=[],
        signal_projection_complete=False,
        consulted_signal_ids=signal_ids,
        candidate_scores=[],
        candidate_scan={"complete": True, "candidate_count": 0},
        selected_result={
            "disposition": "duplicate",
            "thread_id": None,
            "duplicate_of_signal_id": str(canonical_signal.id),
            "reason_code": None,
        },
    )
    return _insert_receipt(
        session, task=task, signal=incoming, request=request, payload=payload
    )


def _candidate_threads(
    session: Session, team: Team, as_of: datetime
) -> list[Thread]:
    return list(
        session.scalars(
            select(Thread)
            .where(
                Thread.team_id == team.id,
                Thread.domain == team.domain,
                Thread.status.in_(("active", "dormant")),
                Thread.created_at <= as_of,
            )
            .order_by(Thread.id)
            .limit(MAX_CANDIDATE_THREADS + 1)
        )
    )


def _deferred_receipt(
    session: Session,
    *,
    task: Task,
    team: Team,
    signal: Signal,
    request: _Request,
    reason_code: str,
    candidate_count_lower_bound: int,
) -> TriageAssessmentResult:
    incoming = _lock_incoming_for_deferred(session, signal.id)
    payload = _assessment_payload(
        task=task,
        signal=incoming,
        request=request,
        assessment_team_revision=team.world_memory_revision,
        candidate_profiles=[],
        candidate_profile_complete=False,
        signal_projection=[],
        signal_projection_complete=False,
        consulted_signal_ids=[incoming.id],
        candidate_scores=[],
        candidate_scan={
            "complete": False,
            "candidate_count_lower_bound": candidate_count_lower_bound,
        },
        selected_result=_deferred(reason_code),
    )
    return _insert_receipt(
        session, task=task, signal=incoming, request=request, payload=payload
    )


def _discover_candidate_rows(
    session: Session,
    *,
    team: Team,
    threads: Sequence[Thread],
    as_of: datetime,
) -> list[Hypothesis]:
    thread_ids = [thread.id for thread in threads]
    if not thread_ids:
        return []
    payload_bytes = session.scalar(
        select(
            func.coalesce(
                func.sum(
                    func.pg_column_size(
                        func.jsonb_build_object(
                            "hypothesis_id", Hypothesis.id,
                            "thread_id", Hypothesis.thread_id,
                            "status", Hypothesis.status,
                        )
                    )
                ),
                0,
            )
        ).where(
            Hypothesis.team_id == team.id,
            Hypothesis.thread_id.in_(thread_ids),
            Hypothesis.created_at <= as_of,
        )
    )
    if isinstance(payload_bytes, int) and payload_bytes > MAX_RECEIPT_PAYLOAD_BYTES:
        raise TriageReceiptError("triage_candidate_profile_payload_bound_exceeded")
    return list(
        session.scalars(
            select(Hypothesis)
            .where(
                Hypothesis.team_id == team.id,
                Hypothesis.thread_id.in_(thread_ids),
                Hypothesis.created_at <= as_of,
            )
            .order_by(Hypothesis.id)
        )
    )


def _evidence_signal_bound_exceeded(
    session: Session,
    *,
    team: Team,
    hypotheses: Sequence[Hypothesis],
    as_of: datetime,
) -> tuple[bool, int]:
    hypothesis_ids = [hypothesis.id for hypothesis in hypotheses]
    if not hypothesis_ids:
        return False, 0
    pairs = session.execute(
        select(Hypothesis.thread_id, EvidenceLink.signal_id)
        .join(EvidenceLink, EvidenceLink.hypothesis_id == Hypothesis.id)
        .where(
            Hypothesis.team_id == team.id,
            EvidenceLink.team_id == team.id,
            EvidenceLink.subject_kind == "hypothesis",
            EvidenceLink.source_kind == "signal",
            EvidenceLink.stance.in_(("supports", "challenges")),
            EvidenceLink.snapshot_ref.is_not(None),
            EvidenceLink.snapshot_hash.is_not(None),
            EvidenceLink.created_at <= as_of,
            Hypothesis.id.in_(hypothesis_ids),
        )
        .distinct()
        .order_by(Hypothesis.thread_id, EvidenceLink.signal_id)
        .limit(
            MAX_CANDIDATE_THREADS * MAX_EVIDENCE_SIGNALS_PER_THREAD + 1
        )
    ).all()
    counts: dict[UUID, int] = defaultdict(int)
    distinct_signals: set[UUID] = set()
    for thread_id, signal_id in pairs:
        if not isinstance(thread_id, UUID) or not isinstance(signal_id, UUID):
            raise _corrupt("triage_evidence_signal_identity_invalid")
        counts[thread_id] += 1
        distinct_signals.add(signal_id)
    exceeded = (
        len(pairs) > MAX_CANDIDATE_THREADS * MAX_EVIDENCE_SIGNALS_PER_THREAD
        or len(distinct_signals) > MAX_EVIDENCE_SIGNALS_TOTAL
        or any(
            count > MAX_EVIDENCE_SIGNALS_PER_THREAD
            for count in counts.values()
        )
    )
    return exceeded, len(distinct_signals)


def _discover_evidence_links(
    session: Session,
    *,
    team: Team,
    hypotheses: Sequence[Hypothesis],
    as_of: datetime,
) -> list[EvidenceLink]:
    hypothesis_ids = [hypothesis.id for hypothesis in hypotheses]
    if not hypothesis_ids:
        return []
    payload_bytes = session.scalar(
        select(
            func.coalesce(
                func.sum(
                    func.pg_column_size(
                        func.jsonb_build_object(
                            "id", EvidenceLink.id,
                            "hypothesis_id", EvidenceLink.hypothesis_id,
                            "signal_id", EvidenceLink.signal_id,
                            "stance", EvidenceLink.stance,
                            "snapshot_ref", EvidenceLink.snapshot_ref,
                            "snapshot_hash", EvidenceLink.snapshot_hash,
                        )
                    )
                ),
                0,
            )
        )
        .where(
            EvidenceLink.team_id == team.id,
            EvidenceLink.subject_kind == "hypothesis",
            EvidenceLink.hypothesis_id.in_(hypothesis_ids),
            EvidenceLink.source_kind == "signal",
            EvidenceLink.stance.in_(("supports", "challenges")),
            EvidenceLink.created_at <= as_of,
            EvidenceLink.snapshot_ref.is_not(None),
            EvidenceLink.snapshot_hash.is_not(None),
        )
    )
    if isinstance(payload_bytes, int) and payload_bytes > MAX_RECEIPT_PAYLOAD_BYTES:
        raise TriageReceiptError("triage_evidence_limit_exceeded")
    return list(
        session.scalars(
            select(EvidenceLink)
            .where(
                EvidenceLink.team_id == team.id,
                EvidenceLink.subject_kind == "hypothesis",
                EvidenceLink.hypothesis_id.in_(hypothesis_ids),
                EvidenceLink.source_kind == "signal",
                EvidenceLink.stance.in_(("supports", "challenges")),
                EvidenceLink.created_at <= as_of,
            )
            .order_by(EvidenceLink.id)
        )
    )


def _validate_and_group_evidence(
    session: Session,
    *,
    team: Team,
    request: _Request,
    links: Sequence[EvidenceLink],
    locked_signals: Mapping[UUID, Signal],
) -> dict[UUID, list[tuple[Signal, EvidenceLink]]]:
    grouped: dict[UUID, list[tuple[Signal, EvidenceLink]]] = defaultdict(list)
    for link in links:
        if link.snapshot_ref is None and link.snapshot_hash is None:
            continue
        if (
            link.snapshot_ref is None
            or link.snapshot_hash is None
            or link.signal_id is None
            or link.hypothesis_id is None
        ):
            raise _corrupt("triage_evidence_link_snapshot_pair_partial")
        evidence_signal = locked_signals.get(link.signal_id)
        if evidence_signal is None:
            raise _corrupt("triage_evidence_signal_not_locked")
        if (
            link.snapshot_ref != evidence_signal.snapshot_ref
            or link.snapshot_hash != evidence_signal.content_hash
        ):
            raise _corrupt("triage_evidence_link_snapshot_mismatch")
        if evidence_signal.domain != team.domain:
            raise _corrupt("triage_evidence_signal_domain_mismatch")
        _require_intake_witness(
            session,
            team_id=team.id,
            signal=evidence_signal,
            as_of=request.task_as_of,
        )
        grouped[link.hypothesis_id].append((evidence_signal, link))
    return grouped


def _score_candidate_threads(
    *,
    incoming_signal: Signal,
    incoming_chunks: Sequence[KnowledgeChunk],
    threads: Sequence[Thread],
    hypotheses: Sequence[Hypothesis],
    evidence_by_hypothesis: Mapping[
        UUID, Sequence[tuple[Signal, EvidenceLink]]
    ],
    evidence_chunks_by_signal: Mapping[UUID, Sequence[KnowledgeChunk]],
) -> list[dict[str, Any]]:
    hypotheses_by_thread: dict[UUID, list[Hypothesis]] = defaultdict(list)
    for hypothesis in hypotheses:
        hypotheses_by_thread[hypothesis.thread_id].append(hypothesis)
    scores: list[dict[str, Any]] = []
    for thread in threads:
        candidate_evidence: list[tuple[Signal, KnowledgeChunk, EvidenceLink]] = []
        for hypothesis in hypotheses_by_thread.get(thread.id, []):
            for evidence_signal, link in evidence_by_hypothesis.get(
                hypothesis.id, []
            ):
                for chunk in evidence_chunks_by_signal.get(evidence_signal.id, []):
                    candidate_evidence.append((evidence_signal, chunk, link))
        if not candidate_evidence:
            continue
        best_score: Decimal | None = None
        best_evidence: dict[str, Any] | None = None
        best_key: tuple[str, int, str, int, str] | None = None
        for evidence_signal, evidence_chunk, evidence_link in candidate_evidence:
            for incoming_chunk in incoming_chunks:
                try:
                    score = cosine_similarity_decimal(
                        incoming_chunk.embedding, evidence_chunk.embedding
                    )
                except TriageMatcherInputError as error:
                    raise _corrupt(error.reason) from error
                tie_key = (
                    str(evidence_signal.id),
                    evidence_chunk.chunk_index,
                    evidence_chunk.chunk_hash,
                    incoming_chunk.chunk_index,
                    incoming_chunk.chunk_hash,
                )
                if best_score is None or score > best_score or (
                    score == best_score
                    and (best_key is None or tie_key < best_key)
                ):
                    best_score = score
                    best_key = tie_key
                    best_evidence = {
                        "evidence_link_id": str(evidence_link.id),
                        "evidence_signal_id": str(evidence_signal.id),
                        "evidence_snapshot_ref": evidence_signal.snapshot_ref,
                        "evidence_content_hash": evidence_signal.content_hash,
                        "evidence_stance": evidence_link.stance,
                        "evidence_chunk_index": evidence_chunk.chunk_index,
                        "evidence_chunk_hash": evidence_chunk.chunk_hash,
                        "evidence_chunking_version": evidence_chunk.chunking_version,
                        "evidence_embedding_space_key": (
                            evidence_chunk.embedding_space_key
                        ),
                        "evidence_embedding_dimensions": (
                            evidence_chunk.embedding_dimensions
                        ),
                        "evidence_vector_fingerprint": vector_fingerprint(
                            evidence_chunk.embedding
                        ),
                        "incoming_signal_id": str(incoming_signal.id),
                        "incoming_snapshot_ref": incoming_signal.snapshot_ref,
                        "incoming_content_hash": incoming_signal.content_hash,
                        "incoming_chunk_index": incoming_chunk.chunk_index,
                        "incoming_chunk_hash": incoming_chunk.chunk_hash,
                        "incoming_chunking_version": incoming_chunk.chunking_version,
                        "incoming_embedding_space_key": (
                            incoming_chunk.embedding_space_key
                        ),
                        "incoming_embedding_dimensions": (
                            incoming_chunk.embedding_dimensions
                        ),
                        "incoming_vector_fingerprint": vector_fingerprint(
                            incoming_chunk.embedding
                        ),
                    }
        if best_score is not None and best_evidence is not None:
            scores.append(
                {
                    "thread_id": str(thread.id),
                    "score": format(best_score, ".6f"),
                    "evidence": best_evidence,
                }
            )
    scores.sort(key=lambda item: str(item["thread_id"]))
    return scores


def _select_result(
    threads: Sequence[Thread], scores: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    if not threads:
        return _deferred("no_eligible_thread")
    if not scores:
        return _deferred("no_compatible_evidence")

    by_id = {str(thread.id): thread for thread in threads}
    ranked = sorted(
        scores,
        key=lambda item: Decimal(str(item["score"])),
        reverse=True,
    )
    best_score = Decimal(str(ranked[0]["score"]))
    if best_score < MINIMUM_SCORE_THRESHOLD:
        return _deferred("insufficient_evidence")

    tied_best = [
        item for item in ranked if Decimal(str(item["score"])) == best_score
    ]
    if len(tied_best) > 1:
        return _deferred("ambiguous_thread_match")
    if len(ranked) > 1:
        second_score = Decimal(str(ranked[1]["score"]))
        if best_score - second_score < WINNER_MARGIN:
            return _deferred("ambiguous_thread_match")

    winner_id = str(ranked[0]["thread_id"])
    winner = by_id.get(winner_id)
    if winner is None:
        raise _corrupt("triage_selected_thread_missing_from_candidates")
    if winner.status == "dormant":
        return _deferred("dormant_thread_requires_reactivation")
    if winner.status != "active":
        raise _corrupt("triage_selected_thread_status_invalid")
    return {
        "disposition": "matched",
        "thread_id": winner_id,
        "duplicate_of_signal_id": None,
        "reason_code": None,
    }


def _assess_threads(
    session: Session,
    *,
    task: Task,
    team: Team,
    signal: Signal,
    request: _Request,
) -> TriageAssessmentResult:
    discovered = _candidate_threads(session, team, request.task_as_of)
    if len(discovered) > MAX_CANDIDATE_THREADS:
        return _deferred_receipt(
            session,
            task=task,
            team=team,
            signal=signal,
            request=request,
            reason_code="evidence_limit_exceeded",
            candidate_count_lower_bound=MAX_CANDIDATE_THREADS + 1,
        )

    locked_threads = list(
        CanonicalLockCoordinator(session).lock_threads(
            [thread.id for thread in discovered]
        )
    )
    candidate_threads = [
        thread
        for thread in locked_threads
        if thread.team_id == team.id
        and thread.domain == team.domain
        and thread.status in {"active", "dormant"}
        and thread.created_at <= request.task_as_of
    ]
    if not candidate_threads:
        return _deferred_receipt(
            session,
            task=task,
            team=team,
            signal=signal,
            request=request,
            reason_code="no_eligible_thread",
            candidate_count_lower_bound=len(discovered),
        )

    try:
        hypotheses = _discover_candidate_rows(
            session,
            team=team,
            threads=candidate_threads,
            as_of=request.task_as_of,
        )
    except TriageReceiptError:
        profiles = [
            _candidate_profile(thread, [], [])
            for thread in candidate_threads
        ]
        payload = _assessment_payload(
            task=task,
            signal=signal,
            request=request,
            assessment_team_revision=team.world_memory_revision,
            candidate_profiles=profiles,
            candidate_profile_complete=False,
            signal_projection=[],
            signal_projection_complete=False,
            consulted_signal_ids=[signal.id],
            candidate_scores=[],
            candidate_scan={
                "complete": False,
                "candidate_count": len(candidate_threads),
                "reason": "candidate_profile_payload_bound_exceeded",
            },
            selected_result=_deferred("evidence_limit_exceeded"),
        )
        return _insert_receipt(
            session, task=task, signal=signal, request=request, payload=payload
        )
    locked_hypotheses = list(
        CanonicalLockCoordinator(session).lock_hypotheses(
            [hypothesis.id for hypothesis in hypotheses]
        )
    )
    exceeded, evidence_signal_count = _evidence_signal_bound_exceeded(
        session,
        team=team,
        hypotheses=locked_hypotheses,
        as_of=request.task_as_of,
    )
    if exceeded:
        profiles = [
            _candidate_profile(thread, [], [])
            for thread in candidate_threads
        ]
        payload = _assessment_payload(
            task=task,
            signal=signal,
            request=request,
            assessment_team_revision=team.world_memory_revision,
            candidate_profiles=profiles,
            candidate_profile_complete=False,
            signal_projection=[],
            signal_projection_complete=False,
            consulted_signal_ids=[signal.id],
            candidate_scores=[],
            candidate_scan={
                "complete": False,
                "evidence_signal_count_lower_bound": evidence_signal_count,
                "candidate_count": len(candidate_threads),
            },
            selected_result=_deferred("evidence_limit_exceeded"),
        )
        return _insert_receipt(
            session, task=task, signal=signal, request=request, payload=payload
        )

    try:
        links = _discover_evidence_links(
            session,
            team=team,
            hypotheses=locked_hypotheses,
            as_of=request.task_as_of,
        )
    except TriageReceiptError:
        profiles = [
            _candidate_profile(thread, [], [])
            for thread in candidate_threads
        ]
        payload = _assessment_payload(
            task=task,
            signal=signal,
            request=request,
            assessment_team_revision=team.world_memory_revision,
            candidate_profiles=profiles,
            candidate_profile_complete=False,
            signal_projection=[],
            signal_projection_complete=False,
            consulted_signal_ids=[signal.id],
            candidate_scores=[],
            candidate_scan={
                "complete": False,
                "candidate_count": len(candidate_threads),
                "evidence_signal_count": evidence_signal_count,
                "reason": "evidence_payload_bound_exceeded",
            },
            selected_result=_deferred("evidence_limit_exceeded"),
        )
        return _insert_receipt(
            session, task=task, signal=signal, request=request, payload=payload
        )

    # Only complete, non-mentions, Signal-backed links are matcher evidence.
    eligible_links: list[EvidenceLink] = []
    for link in links:
        if link.snapshot_ref is None and link.snapshot_hash is None:
            continue
        if link.snapshot_ref is None or link.snapshot_hash is None:
            raise _corrupt("triage_evidence_link_snapshot_pair_partial")
        if link.signal_id is None or link.hypothesis_id is None:
            raise _corrupt("triage_evidence_link_identity_invalid")
        eligible_links.append(link)

    consulted_ids = sorted(
        {signal.id, *(link.signal_id for link in eligible_links if link.signal_id)}
    )
    locked_signals = _lock_signals(session, consulted_ids)
    incoming_signal = locked_signals[signal.id]
    if (
        incoming_signal.snapshot_ref != signal.snapshot_ref
        or incoming_signal.content_hash != signal.content_hash
    ):
        raise _corrupt("triage_incoming_signal_changed_before_lock")
    evidence_by_hypothesis = _validate_and_group_evidence(
        session,
        team=team,
        request=request,
        links=eligible_links,
        locked_signals=locked_signals,
    )
    hypotheses_by_thread: dict[UUID, list[Hypothesis]] = defaultdict(list)
    for hypothesis in locked_hypotheses:
        hypotheses_by_thread[hypothesis.thread_id].append(hypothesis)
    hypotheses_by_id = {
        hypothesis.id: hypothesis for hypothesis in locked_hypotheses
    }
    links_by_thread: dict[UUID, list[EvidenceLink]] = defaultdict(list)
    for link in eligible_links:
        hypothesis = hypotheses_by_id.get(link.hypothesis_id)
        if hypothesis is not None:
            links_by_thread[hypothesis.thread_id].append(link)
    profiles = [
        _candidate_profile(
            thread,
            hypotheses_by_thread.get(thread.id, []),
            links_by_thread.get(thread.id, []),
        )
        for thread in candidate_threads
    ]

    try:
        incoming_chunks, incoming_manifest = _load_projection(
            session,
            signal=incoming_signal,
            embedding_space_key=request.pins.embedding_space_key,
            incoming=True,
        )
        evidence_chunks_by_signal: dict[UUID, list[KnowledgeChunk]] = {}
        projection_manifest = [incoming_manifest]
        for evidence_id in sorted(set(consulted_ids) - {signal.id}):
            evidence_signal = locked_signals[evidence_id]
            chunks, manifest = _load_projection(
                session,
                signal=evidence_signal,
                embedding_space_key=request.pins.embedding_space_key,
                incoming=False,
            )
            evidence_chunks_by_signal[evidence_id] = chunks
            projection_manifest.append(manifest)
    except TriageIncomingProjectionUnavailable:
        raise
    except TriageReceiptError as error:
        if error.reason != "triage_evidence_limit_exceeded":
            raise
        payload = _assessment_payload(
            task=task,
            signal=incoming_signal,
            request=request,
            assessment_team_revision=team.world_memory_revision,
            candidate_profiles=profiles,
            candidate_profile_complete=True,
            signal_projection=[],
            signal_projection_complete=False,
            consulted_signal_ids=consulted_ids,
            candidate_scores=[],
            candidate_scan={
                "complete": False,
                "candidate_count": len(candidate_threads),
                "evidence_signal_count": evidence_signal_count,
                "reason": "chunk_count_bound_exceeded",
            },
            selected_result=_deferred("evidence_limit_exceeded"),
        )
        return _insert_receipt(
            session, task=task, signal=incoming_signal, request=request, payload=payload
        )
    projection_manifest.sort(key=lambda item: str(item["signal_id"]))

    scores = _score_candidate_threads(
        incoming_signal=incoming_signal,
        incoming_chunks=incoming_chunks,
        threads=candidate_threads,
        hypotheses=locked_hypotheses,
        evidence_by_hypothesis=evidence_by_hypothesis,
        evidence_chunks_by_signal=evidence_chunks_by_signal,
    )
    selected = _select_result(candidate_threads, scores)
    payload = _assessment_payload(
        task=task,
        signal=incoming_signal,
        request=request,
        assessment_team_revision=team.world_memory_revision,
        candidate_profiles=profiles,
        candidate_profile_complete=True,
        signal_projection=projection_manifest,
        signal_projection_complete=True,
        consulted_signal_ids=consulted_ids,
        candidate_scores=scores,
        candidate_scan={
            "complete": True,
            "candidate_count": len(candidate_threads),
            "evidence_signal_count": evidence_signal_count,
        },
        selected_result=selected,
    )
    return _insert_receipt(
        session,
        task=task,
        signal=incoming_signal,
        request=request,
        payload=payload,
    )


def assess_triage_in_session(
    session: Session,
    *,
    task_id: UUID,
    attempt: int,
    expected_embedding_space_key: str | None = None,
) -> TriageAssessmentResult:
    """Assess and stage one receipt in the caller's READ COMMITTED transaction."""
    _require_read_committed(session)
    if not isinstance(task_id, UUID):
        raise TriageReceiptError("triage_task_id_must_be_uuid")
    coordinator = CanonicalLockCoordinator(session)
    try:
        task = coordinator.lock_task(task_id)
    except LockAcquisitionError as error:
        raise TriageReceiptError("triage_task_not_found") from error
    except LockOrderViolation as error:
        raise TriageReceiptError("triage_task_lock_order_invalid") from error
    _validate_task(task, task_id, attempt)
    request, signal = _validate_request_event(session, task)

    existing = _existing_receipt(
        session, task=task, signal=signal, request=request
    )
    if existing is not None:
        return existing

    pins = request.pins
    if (
        pins.matcher_id != TRIAGE_MATCHER_ID
        or pins.matcher_version != TRIAGE_MATCHER_VERSION
        or pins.chunking_version != CHUNKING_VERSION
        or pins.chunking_version != TRIAGE_CHUNKING_VERSION
        or (
            expected_embedding_space_key is not None
            and pins.embedding_space_key != expected_embedding_space_key
        )
    ):
        return TriageAssessmentResult(
            outcome="pins_superseded",
            task_id=task.id,
            event_id=None,
            payload=None,
            reason_code="matching_pins_superseded",
        )

    try:
        team = coordinator.lock_team(task.team_id)
    except LockAcquisitionError as error:
        raise TriageReceiptError("triage_team_not_found") from error
    except LockOrderViolation as error:
        raise TriageReceiptError("triage_team_lock_order_invalid") from error
    _validate_team_policy(session, team, signal, task, request)
    _require_intake_witness(
        session, team_id=team.id, signal=signal, as_of=request.task_as_of
    )

    canonical = session.scalar(
        select(TeamCanonicalSignal).where(
            TeamCanonicalSignal.team_id == team.id,
            TeamCanonicalSignal.content_hash == signal.content_hash,
        )
    )
    if canonical is None:
        raise _corrupt("triage_team_canonical_signal_association_missing")
    if canonical.canonical_signal_id != signal.id:
        canonical_signal = session.get(Signal, canonical.canonical_signal_id)
        if canonical_signal is None:
            raise _corrupt("triage_canonical_duplicate_signal_missing")
        if canonical_signal.content_hash != signal.content_hash:
            raise _corrupt("triage_canonical_duplicate_hash_mismatch")
        _require_intake_witness(
            session,
            team_id=team.id,
            signal=canonical_signal,
            as_of=request.task_as_of,
        )
        return _make_duplicate_receipt(
            session,
            task=task,
            team=team,
            signal=signal,
            canonical=canonical,
            request=request,
        )

    return _assess_threads(
        session,
        task=task,
        team=team,
        signal=signal,
        request=request,
    )


def record_triage_assessment_receipt(
    session_factory: sessionmaker[Session],
    *,
    task_id: UUID,
    attempt: int,
    expected_embedding_space_key: str | None = None,
) -> TriageAssessmentResult:
    """Own and commit Transaction 1; commit only the immutable receipt Event."""
    with session_factory.begin() as session:
        result = assess_triage_in_session(
            session,
            task_id=task_id,
            attempt=attempt,
            expected_embedding_space_key=expected_embedding_space_key,
        )
    return result
