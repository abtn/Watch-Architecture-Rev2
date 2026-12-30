"""Deterministic, Thread-scoped Context for RW-3 update_thread Tasks."""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from core.context_assembly import (
    KnowledgeRetriever,
    TaskContextError,
    validate_team_experience_passage,
)
from core.database_locking import CanonicalLockCoordinator, LockAcquisitionError
from core.embeddings import EmbeddingSpace
from core.knowledge_index import (
    CHUNK_MAX_CHARACTERS,
    KnowledgeIndexError,
    RetrievedPassage,
)
from core.models import (
    ConfidenceChange,
    Event,
    EvidenceLink,
    Hypothesis,
    Outcome,
    Signal,
    SignalDisposition,
    Task,
    Team,
    TeamPolicy,
    Thread,
)
from core.snapshot_store import SnapshotIntegrityError, SnapshotStore
from core.update_thread import (
    MAX_ATTEMPTS,
    REQUEST_EVENT_TYPE,
    UpdateThreadTaskEnvelope,
    UpdateThreadTaskError,
    load_pinned_policy,
    validate_update_thread_policy,
    validate_update_thread_task_request,
)

CONTEXT_EVENT_TYPE = "update_thread_context_assembled"
CONTEXT_SCHEMA_VERSION = "rw3-update-thread-context-v1"
MAX_HYPOTHESES = 8
MAX_EVIDENCE_LINKS = 8
MAX_SOURCE_SNAPSHOTS = 8
MAX_EVIDENCE_CHARACTERS = 8_000
MAX_ASSEMBLY_RETRIES = 3

CONTEXT_SCHEMA_VERSION_V2 = "rw3-update-thread-context-v2"
V2_MAX_HYPOTHESES = 32
V2_MAX_EVIDENCE_LINKS = 32
V2_MAX_EVIDENCE_CHARACTERS = 16_000
V2_MAX_CONFIDENCE_CHANGES = 32
V2_MAX_INCOMING_SIGNALS = 4
V2_MAX_SIGNAL_TEXT_CHARACTERS = 16_000
V2_MAX_TOTAL_SIGNAL_CHARACTERS = 24_000
V2_MAX_TEAM_EXPERIENCE_PASSAGES = 6
V2_MAX_TEAM_EXPERIENCE_CHARACTERS = 6_000


class UpdateThreadContextError(ValueError):
    """The canonical update_thread Context is invalid or exceeds its bounds."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class AssembledUpdateThreadContext:
    task_id: UUID
    team_id: UUID
    thread_id: UUID
    attempt: int
    snapshot_ref: str
    content_hash: str
    event_id: UUID
    manifest: dict[str, Any]
    document: dict[str, Any]
    replayed: bool = False


def _canonical_json(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _is_exact_int(value: Any) -> bool:
    """JSON booleans must never satisfy an integer protocol field."""
    return isinstance(value, int) and not isinstance(value, bool)


def _utc(value: datetime) -> str:
    if value.tzinfo is None:
        raise UpdateThreadContextError("world_memory_timestamp_not_timezone_aware")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace(
        "+00:00", "Z"
    )


class UpdateThreadContextAssembler:
    """Assemble and persist one immutable Context for an admitted Task attempt.

    This component does not admit/finalize Tasks, invoke a provider, retrieve
    Team Experience, or write world-memory business rows.
    """

    def __init__(
        self,
        session_factory: sessionmaker[Session] | None,
        snapshot_store: SnapshotStore,
        *,
        context_version: Literal["v1", "v2"] | None = None,
        team_experience_retriever: KnowledgeRetriever | None = None,
    ) -> None:
        if context_version is not None and context_version not in ("v1", "v2"):
            raise UpdateThreadContextError("update_thread_context_version_invalid")
        if context_version == "v1" and team_experience_retriever is not None:
            raise UpdateThreadContextError(
                "update_thread_context_v1_disallows_team_experience"
            )
        self._session_factory = session_factory
        self._snapshot_store = snapshot_store
        self._context_version = context_version
        self._team_experience_retriever = team_experience_retriever

    def assemble(
        self, task_id: UUID, attempt: int
    ) -> AssembledUpdateThreadContext:
        if self._session_factory is None:
            raise UpdateThreadContextError(
                "update_thread_context_session_factory_required"
            )
        if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
            raise UpdateThreadContextError("update_thread_attempt_invalid")

        with self._session_factory() as session:
            task = session.scalar(select(Task).where(Task.id == task_id))
            if (
                task is None
                or task.status != "running"
                or task.attempt_count != attempt
            ):
                raise UpdateThreadContextError(
                    "update_thread_task_attempt_not_current"
                )
            try:
                request = validate_update_thread_task_request(session, task)
            except UpdateThreadTaskError as error:
                raise UpdateThreadContextError(error.reason) from error

        if self._context_version == "v1":
            if request.signal_id is not None:
                raise UpdateThreadContextError(
                    "update_thread_context_v1_disallows_signal_id"
                )
            return self._assemble_v1(task_id, attempt)

        use_v2 = (
            self._context_version == "v2"
            or request.signal_id is not None
            or self._team_experience_retriever is not None
        )
        if use_v2:
            return self._assemble_v2(task_id, attempt)
        return self._assemble_v1(task_id, attempt)

    def _assemble_v1(
        self, task_id: UUID, attempt: int
    ) -> AssembledUpdateThreadContext:
        if self._session_factory is None:
            raise UpdateThreadContextError(
                "update_thread_context_session_factory_required"
            )
        if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
            raise UpdateThreadContextError("update_thread_attempt_invalid")

        for _ in range(MAX_ASSEMBLY_RETRIES):
            assembled_at = datetime.now(timezone.utc)
            # TX 1: lock-free REPEATABLE READ snapshot build so SnapshotStore.put()
            # fsync never runs while holding database row locks.
            with self._session_factory.begin() as session:
                session.connection(
                    execution_options={"isolation_level": "REPEATABLE READ"}
                )
                task = session.scalar(select(Task).where(Task.id == task_id))
                if (
                    task is None
                    or task.status != "running"
                    or task.attempt_count != attempt
                ):
                    raise UpdateThreadContextError(
                        "update_thread_task_attempt_not_current"
                    )
                try:
                    request = validate_update_thread_task_request(session, task)
                except UpdateThreadTaskError as error:
                    raise UpdateThreadContextError(error.reason) from error

                team = session.scalar(select(Team).where(Team.id == task.team_id))
                thread = session.scalar(
                    select(Thread).where(
                        Thread.id == request.thread_id,
                        Thread.team_id == task.team_id,
                    )
                )
                if team is None or team.status != "active":
                    raise UpdateThreadContextError("update_thread_team_not_active")
                if thread is None or thread.status == "resolved":
                    raise UpdateThreadContextError(
                        "update_thread_target_not_available"
                    )

                policy = session.scalar(
                    select(TeamPolicy).where(
                        TeamPolicy.team_id == task.team_id,
                        TeamPolicy.version == task.policy_version,
                    )
                )
                if policy is None:
                    raise UpdateThreadContextError("update_thread_policy_missing")
                try:
                    validate_update_thread_policy(policy, task.team_id)
                except UpdateThreadTaskError as error:
                    raise UpdateThreadContextError(error.reason) from error

                prior = self._prior_context(session, task, request, attempt)
                if prior is not None:
                    return prior

                hypotheses = list(
                    session.scalars(
                        select(Hypothesis)
                        .where(
                            Hypothesis.team_id == task.team_id,
                            Hypothesis.thread_id == thread.id,
                            Hypothesis.status == "active",
                        )
                        .order_by(Hypothesis.created_at, Hypothesis.id)
                        .limit(MAX_HYPOTHESES + 1)
                    )
                )
                if len(hypotheses) > MAX_HYPOTHESES:
                    raise UpdateThreadContextError(
                        "update_thread_hypothesis_bound_exceeded"
                    )
                links = self._load_evidence_links(
                    session, task.team_id, [item.id for item in hypotheses]
                )
                manifest, document, snapshot_bytes, content_hash = (
                    self._build_context_document(
                        session,
                        task,
                        team,
                        thread,
                        policy,
                        attempt,
                        assembled_at,
                        hypotheses,
                        links,
                    )
                )

            # Persist snapshot outside all database transactions and locks.
            snapshot_ref, stored_hash = self._snapshot_store.put(snapshot_bytes)
            if stored_hash != content_hash:
                raise UpdateThreadContextError(
                    "update_thread_context_snapshot_hash_mismatch"
                )

            # TX 2: acquire canonical locks, re-verify context state equals the
            # persisted snapshot, and durably record the context Event.
            with self._session_factory.begin() as session:
                coordinator = CanonicalLockCoordinator(session)
                try:
                    task = coordinator.lock_task(task_id)
                except LockAcquisitionError as error:
                    if str(error) == "task_not_found":
                        raise UpdateThreadContextError(
                            "update_thread_task_attempt_not_current"
                        ) from error
                    raise
                if task.status != "running" or task.attempt_count != attempt:
                    raise UpdateThreadContextError(
                        "update_thread_task_attempt_not_current"
                    )
                try:
                    request = validate_update_thread_task_request(session, task)
                except UpdateThreadTaskError as error:
                    raise UpdateThreadContextError(error.reason) from error

                try:
                    team = coordinator.lock_team(task.team_id)
                except LockAcquisitionError as error:
                    if str(error) == "team_not_found":
                        raise UpdateThreadContextError(
                            "update_thread_team_not_active"
                        ) from error
                    raise
                if team.status != "active":
                    raise UpdateThreadContextError("update_thread_team_not_active")

                try:
                    (thread,) = coordinator.lock_threads([request.thread_id])
                except LockAcquisitionError as error:
                    if str(error) == "thread_not_found_or_team_mismatch":
                        raise UpdateThreadContextError(
                            "update_thread_target_not_available"
                        ) from error
                    raise
                if thread.status == "resolved":
                    raise UpdateThreadContextError(
                        "update_thread_target_not_available"
                    )

                try:
                    policy = load_pinned_policy(
                        session, task.team_id, task.policy_version
                    )
                except UpdateThreadTaskError as error:
                    raise UpdateThreadContextError(error.reason) from error

                prior = self._prior_context(session, task, request, attempt)
                if prior is not None:
                    return prior

                with session.no_autoflush:
                    candidate_ids = list(
                        session.scalars(
                            select(Hypothesis.id)
                            .where(
                                Hypothesis.team_id == task.team_id,
                                Hypothesis.thread_id == thread.id,
                                Hypothesis.status == "active",
                            )
                            .order_by(Hypothesis.created_at, Hypothesis.id)
                            .limit(MAX_HYPOTHESES + 1)
                        )
                    )
                if len(candidate_ids) > MAX_HYPOTHESES:
                    raise UpdateThreadContextError(
                        "update_thread_hypothesis_bound_exceeded"
                    )
                locked_by_id = {
                    item.id: item
                    for item in coordinator.lock_hypotheses(candidate_ids)
                }
                hypotheses = sorted(
                    (
                        item
                        for item in locked_by_id.values()
                        if item.status == "active" and item.thread_id == thread.id
                    ),
                    key=lambda item: (item.created_at, item.id),
                )
                links = self._load_evidence_links(
                    session, task.team_id, [item.id for item in hypotheses]
                )
                tx2_manifest, tx2_document, _, tx2_hash = (
                    self._build_context_document(
                        session,
                        task,
                        team,
                        thread,
                        policy,
                        attempt,
                        assembled_at,
                        hypotheses,
                        links,
                    )
                )
                if tx2_hash != content_hash:
                    continue

                event = Event(
                    id=uuid4(),
                    task_id=task.id,
                    type=CONTEXT_EVENT_TYPE,
                    payload={
                        "schema_version": 1,
                        "task_id": str(task.id),
                        "team_id": str(task.team_id),
                        "thread_id": str(thread.id),
                        "attempt": attempt,
                        "policy_version": task.policy_version,
                        "snapshot_ref": snapshot_ref,
                        "content_hash": content_hash,
                        "manifest": tx2_manifest,
                    },
                    created_at=assembled_at,
                )
                session.add(event)
                session.flush()
                return AssembledUpdateThreadContext(
                    task_id=task.id,
                    team_id=task.team_id,
                    thread_id=thread.id,
                    attempt=attempt,
                    snapshot_ref=snapshot_ref,
                    content_hash=content_hash,
                    event_id=event.id,
                    manifest=tx2_manifest,
                    document=tx2_document,
                )

        raise UpdateThreadContextError(
            "update_thread_context_concurrently_modified"
        )


    def _retrieve_team_experience(
        self, task_id: UUID, attempt: int
    ) -> tuple[
        AssembledUpdateThreadContext | None,
        tuple[RetrievedPassage, ...],
        str | None,
        bool,
    ]:
        session_factory = self._session_factory
        if session_factory is None:
            raise UpdateThreadContextError(
                "update_thread_context_session_factory_required"
            )
        retriever = self._team_experience_retriever
        if retriever is None:
            return None, (), None, False

        with session_factory() as session:
            task = session.scalar(select(Task).where(Task.id == task_id))
            if (
                task is None
                or task.status != "running"
                or task.attempt_count != attempt
            ):
                raise UpdateThreadContextError(
                    "update_thread_task_attempt_not_current"
                )
            try:
                request = validate_update_thread_task_request(session, task)
            except UpdateThreadTaskError as error:
                raise UpdateThreadContextError(error.reason) from error

            prior = self._prior_context(session, task, request, attempt)
            if prior is not None:
                return prior, (), None, False

            team = session.scalar(select(Team).where(Team.id == task.team_id))
            thread = session.scalar(
                select(Thread).where(
                    Thread.id == request.thread_id,
                    Thread.team_id == task.team_id,
                )
            )
            if team is None or team.status != "active":
                raise UpdateThreadContextError("update_thread_team_not_active")
            if thread is None or thread.status == "resolved":
                raise UpdateThreadContextError(
                    "update_thread_target_not_available"
                )
            statements = list(
                session.scalars(
                    select(Hypothesis.statement)
                    .where(
                        Hypothesis.team_id == task.team_id,
                        Hypothesis.thread_id == thread.id,
                        Hypothesis.status == "active",
                    )
                    .order_by(Hypothesis.created_at, Hypothesis.id)
                )
            )
            retrieval_query = "\n".join([thread.title, *statements]).strip()
            team_id = team.id

        try:
            retrieved = tuple(retriever.retrieve(team_id, retrieval_query))
        except KnowledgeIndexError as error:
            raise UpdateThreadContextError(error.reason) from error
        except Exception:
            raise UpdateThreadContextError(
                "team_experience_retrieval_failed"
            ) from None

        team_passages = tuple(
            passage for passage in retrieved
            if passage.logical_core == "team_experience"
        )
        seen_chunk_ids: set[UUID] = set()
        for passage in team_passages:
            if (
                not isinstance(passage.chunk_id, UUID)
                or passage.chunk_id in seen_chunk_ids
            ):
                raise UpdateThreadContextError(
                    "team_experience_duplicate_chunk_id"
                )
            seen_chunk_ids.add(passage.chunk_id)
            if (
                not isinstance(passage.text, str)
                or not passage.text
                or len(passage.text) > CHUNK_MAX_CHARACTERS
                or type(passage.chunk_index) is not int
                or passage.chunk_index < 0
                or type(passage.truncated) is not bool
                or not isinstance(passage.chunk_hash, str)
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", passage.chunk_hash)
                or not isinstance(passage.content_hash, str)
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", passage.content_hash)
                or not isinstance(passage.knowledge_item_id, UUID)
                or type(passage.knowledge_item_version) is not int
                or passage.knowledge_item_version < 1
                or not isinstance(passage.origin_learning_change_id, UUID)
                or not isinstance(passage.current_learning_change_id, UUID)
                or not isinstance(passage.content_hash_scheme, str)
                or not passage.content_hash_scheme
                or isinstance(passage.score, bool)
                or not isinstance(passage.score, (int, float))
                or not math.isfinite(passage.score)
                or passage.score < 0
            ):
                raise UpdateThreadContextError("invalid_retrieval_passage")
            if (
                isinstance(passage.embedding_dimensions, bool)
                or not isinstance(passage.embedding_dimensions, int)
                or passage.embedding_dimensions <= 0
                or not isinstance(passage.embedding_provider, str)
                or not passage.embedding_provider
                or not isinstance(passage.embedding_model, str)
                or not passage.embedding_model
                or not isinstance(passage.embedding_revision, str)
                or not passage.embedding_revision
                or not isinstance(passage.embedding_configuration, str)
                or not passage.embedding_configuration
            ):
                raise UpdateThreadContextError("invalid_embedding_identity")
            try:
                space = EmbeddingSpace(
                    provider=passage.embedding_provider,
                    model=passage.embedding_model,
                    revision=passage.embedding_revision,
                    dimensions=passage.embedding_dimensions,
                    configuration=passage.embedding_configuration,
                )
            except ValueError as error:
                raise UpdateThreadContextError(
                    "invalid_embedding_identity"
                ) from error
            if space.key != passage.embedding_space_key:
                raise UpdateThreadContextError("embedding_identity_mismatch")

        selected: list[RetrievedPassage] = []
        selected_characters = 0
        for passage in team_passages:
            if len(selected) >= V2_MAX_TEAM_EXPERIENCE_PASSAGES:
                break
            if (
                selected_characters + len(passage.text)
                > V2_MAX_TEAM_EXPERIENCE_CHARACTERS
            ):
                break
            selected.append(passage)
            selected_characters += len(passage.text)
        truncated = len(selected) < len(team_passages)
        return None, tuple(selected), retrieval_query, truncated

    def _assemble_v2(
        self, task_id: UUID, attempt: int
    ) -> AssembledUpdateThreadContext:
        if self._session_factory is None:
            raise UpdateThreadContextError(
                "update_thread_context_session_factory_required"
            )
        prior, team_experience, retrieval_query, team_experience_truncated = (
            self._retrieve_team_experience(task_id, attempt)
        )
        if prior is not None:
            return prior

        assembled_at = datetime.now(timezone.utc)
        for _ in range(MAX_ASSEMBLY_RETRIES):
            with self._session_factory.begin() as session:
                session.connection(
                    execution_options={"isolation_level": "REPEATABLE READ"}
                )
                task = session.scalar(select(Task).where(Task.id == task_id))
                if (
                    task is None
                    or task.status != "running"
                    or task.attempt_count != attempt
                ):
                    raise UpdateThreadContextError(
                        "update_thread_task_attempt_not_current"
                    )
                try:
                    request = validate_update_thread_task_request(session, task)
                except UpdateThreadTaskError as error:
                    raise UpdateThreadContextError(error.reason) from error
                team = session.scalar(select(Team).where(Team.id == task.team_id))
                thread = session.scalar(
                    select(Thread).where(
                        Thread.id == request.thread_id,
                        Thread.team_id == task.team_id,
                    )
                )
                if team is None or team.status != "active":
                    raise UpdateThreadContextError("update_thread_team_not_active")
                if thread is None or thread.status == "resolved":
                    raise UpdateThreadContextError(
                        "update_thread_target_not_available"
                    )
                policy = session.scalar(
                    select(TeamPolicy).where(
                        TeamPolicy.team_id == task.team_id,
                        TeamPolicy.version == task.policy_version,
                    )
                )
                if policy is None:
                    raise UpdateThreadContextError("update_thread_policy_missing")
                try:
                    validate_update_thread_policy(policy, task.team_id)
                except UpdateThreadTaskError as error:
                    raise UpdateThreadContextError(error.reason) from error
                prior = self._prior_context(session, task, request, attempt)
                if prior is not None:
                    return prior
                hypotheses = list(
                    session.scalars(
                        select(Hypothesis)
                        .where(
                            Hypothesis.team_id == task.team_id,
                            Hypothesis.thread_id == thread.id,
                            Hypothesis.status == "active",
                        )
                        .order_by(
                            Hypothesis.last_touched_at.desc(),
                            Hypothesis.created_at.desc(),
                            Hypothesis.id.desc(),
                        )
                        .limit(V2_MAX_HYPOTHESES)
                    )
                )
                hypotheses.sort(key=lambda item: (item.created_at, item.id))
                manifest, document, snapshot_bytes, content_hash = (
                    self._build_v2_context_document(
                        session,
                        task,
                        team,
                        thread,
                        policy,
                        request,
                        attempt,
                        assembled_at,
                        hypotheses,
                        team_experience,
                        retrieval_query,
                        team_experience_truncated,
                    )
                )

            snapshot_ref, stored_hash = self._snapshot_store.put(snapshot_bytes)
            if stored_hash != content_hash:
                raise UpdateThreadContextError(
                    "update_thread_context_snapshot_hash_mismatch"
                )

            with self._session_factory.begin() as session:
                coordinator = CanonicalLockCoordinator(session)
                try:
                    task = coordinator.lock_task(task_id)
                except LockAcquisitionError as error:
                    if str(error) == "task_not_found":
                        raise UpdateThreadContextError(
                            "update_thread_task_attempt_not_current"
                        ) from error
                    raise
                if task.status != "running" or task.attempt_count != attempt:
                    raise UpdateThreadContextError(
                        "update_thread_task_attempt_not_current"
                    )
                try:
                    request = validate_update_thread_task_request(session, task)
                except UpdateThreadTaskError as error:
                    raise UpdateThreadContextError(error.reason) from error
                try:
                    team = coordinator.lock_team(task.team_id)
                except LockAcquisitionError as error:
                    if str(error) == "team_not_found":
                        raise UpdateThreadContextError(
                            "update_thread_team_not_active"
                        ) from error
                    raise
                if team.status != "active":
                    raise UpdateThreadContextError("update_thread_team_not_active")
                try:
                    (thread,) = coordinator.lock_threads([request.thread_id])
                except LockAcquisitionError as error:
                    if str(error) == "thread_not_found_or_team_mismatch":
                        raise UpdateThreadContextError(
                            "update_thread_target_not_available"
                        ) from error
                    raise
                if thread.status == "resolved":
                    raise UpdateThreadContextError(
                        "update_thread_target_not_available"
                    )
                try:
                    policy = load_pinned_policy(
                        session, task.team_id, task.policy_version
                    )
                except UpdateThreadTaskError as error:
                    raise UpdateThreadContextError(error.reason) from error
                prior = self._prior_context(session, task, request, attempt)
                if prior is not None:
                    return prior
                with session.no_autoflush:
                    candidate_ids = list(
                        session.scalars(
                            select(Hypothesis.id)
                            .where(
                                Hypothesis.team_id == task.team_id,
                                Hypothesis.thread_id == thread.id,
                                Hypothesis.status == "active",
                            )
                            .order_by(
                                Hypothesis.last_touched_at.desc(),
                                Hypothesis.created_at.desc(),
                                Hypothesis.id.desc(),
                            )
                            .limit(V2_MAX_HYPOTHESES)
                        )
                    )
                locked_by_id = {
                    item.id: item
                    for item in coordinator.lock_hypotheses(candidate_ids)
                }
                hypotheses = sorted(
                    (
                        item for item in locked_by_id.values()
                        if item.status == "active" and item.thread_id == thread.id
                    ),
                    key=lambda item: (item.created_at, item.id),
                )
                manifest, document, _, tx2_hash = self._build_v2_context_document(
                    session,
                    task,
                    team,
                    thread,
                    policy,
                    request,
                    attempt,
                    assembled_at,
                    hypotheses,
                    team_experience,
                    retrieval_query,
                    team_experience_truncated,
                )
                if tx2_hash != content_hash:
                    continue
                event = Event(
                    id=uuid4(),
                    task_id=task.id,
                    type=CONTEXT_EVENT_TYPE,
                    payload={
                        "schema_version": 1,
                        "task_id": str(task.id),
                        "team_id": str(task.team_id),
                        "thread_id": str(thread.id),
                        "attempt": attempt,
                        "policy_version": task.policy_version,
                        "snapshot_ref": snapshot_ref,
                        "content_hash": content_hash,
                        "manifest": manifest,
                    },
                    created_at=assembled_at,
                )
                session.add(event)
                session.flush()
                return AssembledUpdateThreadContext(
                    task_id=task.id,
                    team_id=task.team_id,
                    thread_id=thread.id,
                    attempt=attempt,
                    snapshot_ref=snapshot_ref,
                    content_hash=content_hash,
                    event_id=event.id,
                    manifest=manifest,
                    document=document,
                )

        raise UpdateThreadContextError(
            "update_thread_context_concurrently_modified"
        )

    def _build_v2_context_document(
        self,
        session: Session,
        task: Task,
        team: Team,
        thread: Thread,
        policy: TeamPolicy,
        request: UpdateThreadTaskEnvelope,
        attempt: int,
        assembled_at: datetime,
        hypotheses: list[Hypothesis],
        team_experience_passages: tuple[RetrievedPassage, ...],
        retrieval_query: str | None,
        team_experience_truncated: bool,
    ) -> tuple[dict[str, Any], dict[str, Any], bytes, str]:
        hypothesis_ids = [item.id for item in hypotheses]
        active_ids = set(hypothesis_ids)
        if len(hypotheses) > V2_MAX_HYPOTHESES:
            raise UpdateThreadContextError(
                "update_thread_hypothesis_bound_exceeded"
            )

        total_evidence_link_count = 0
        newest_links: list[EvidenceLink] = []
        if hypothesis_ids:
            total_evidence_link_count = int(
                session.scalar(
                    select(func.count(EvidenceLink.id)).where(
                        EvidenceLink.team_id == task.team_id,
                        EvidenceLink.subject_kind == "hypothesis",
                        EvidenceLink.hypothesis_id.in_(hypothesis_ids),
                    )
                )
                or 0
            )
            newest_links = list(
                session.scalars(
                    select(EvidenceLink)
                    .where(
                        EvidenceLink.team_id == task.team_id,
                        EvidenceLink.subject_kind == "hypothesis",
                        EvidenceLink.hypothesis_id.in_(hypothesis_ids),
                    )
                    .order_by(
                        EvidenceLink.created_at.desc(),
                        EvidenceLink.id.desc(),
                    )
                    .limit(V2_MAX_EVIDENCE_LINKS)
                )
            )

        source_cache: dict[str, tuple[str, str]] = {}
        verified_links: list[
            tuple[EvidenceLink, str, str, str]
        ] = []
        for link in newest_links:
            if link.hypothesis_id not in active_ids:
                raise UpdateThreadContextError(
                    "update_thread_evidence_hypothesis_mismatch"
                )
            reference, expected_hash = self._source_snapshot(session, team, link)
            if (
                link.snapshot_ref != reference
                or link.snapshot_hash != expected_hash
            ):
                raise UpdateThreadContextError(
                    "update_thread_evidence_snapshot_stale"
                )
            cached = source_cache.get(reference)
            if cached is None:
                try:
                    raw = self._snapshot_store.read(reference)
                except SnapshotIntegrityError as error:
                    raise UpdateThreadContextError(
                        "update_thread_source_snapshot_integrity_failure"
                    ) from error
                actual_hash = "sha256:" + hashlib.sha256(raw).hexdigest()
                if actual_hash != expected_hash:
                    raise UpdateThreadContextError(
                        "update_thread_source_snapshot_hash_mismatch"
                    )
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError as error:
                    raise UpdateThreadContextError(
                        "update_thread_source_snapshot_not_utf8"
                    ) from error
                cached = (text, actual_hash)
                source_cache[reference] = cached
            source_text, _ = cached
            quote = link.quote_text
            if (
                (
                    quote is None
                    and (
                        link.quote_start is not None or link.quote_end is not None
                    )
                )
                or (
                    quote is not None
                    and (
                        link.quote_start is None or link.quote_end is None
                    )
                )
            ):
                raise UpdateThreadContextError(
                    "update_thread_evidence_quote_shape_invalid"
                )
            if quote is not None and (
                not quote
                or link.quote_start is None
                or link.quote_end is None
                or link.quote_start < 0
                or link.quote_end <= link.quote_start
                or link.quote_end > len(source_text)
                or source_text[link.quote_start:link.quote_end] != quote
            ):
                raise UpdateThreadContextError(
                    "update_thread_evidence_quote_mismatch"
                )
            verified_links.append((link, reference, expected_hash, source_text))

        selected_newest: list[EvidenceLink] = []
        selected_characters = 0
        for link, _, _, _ in verified_links:
            quote_length = len(link.quote_text) if link.quote_text is not None else 0
            if selected_characters + quote_length > V2_MAX_EVIDENCE_CHARACTERS:
                break
            selected_newest.append(link)
            selected_characters += quote_length
        selected_ids = {link.id for link in selected_newest}
        selected_verified = [
            item for item in verified_links if item[0].id in selected_ids
        ]
        selected_verified.sort(
            key=lambda item: (item[0].created_at, item[0].id)
        )
        evidence_links_truncated = (
            len(selected_newest) < total_evidence_link_count
        )
        source_snapshots: dict[str, dict[str, str]] = {}
        evidence_documents: list[dict[str, Any]] = []
        for link, reference, expected_hash, _ in selected_verified:
            source_snapshots[reference] = {
                "snapshot_ref": reference,
                "snapshot_hash": expected_hash,
            }
            evidence_documents.append(
                {
                    "id": str(link.id),
                    "hypothesis_id": str(link.hypothesis_id),
                    "source_kind": link.source_kind,
                    "signal_id": str(link.signal_id) if link.signal_id else None,
                    "outcome_id": str(link.outcome_id) if link.outcome_id else None,
                    "stance": link.stance,
                    "snapshot_ref": reference,
                    "snapshot_hash": expected_hash,
                    "quote_text": link.quote_text,
                    "quote_start": link.quote_start,
                    "quote_end": link.quote_end,
                    "created_at": _utc(link.created_at),
                }
            )
        ordered_snapshots = [
            source_snapshots[reference] for reference in sorted(source_snapshots)
        ]

        total_confidence_change_count = 0
        confidence_changes: list[ConfidenceChange] = []
        if hypothesis_ids:
            total_confidence_change_count = int(
                session.scalar(
                    select(func.count(ConfidenceChange.id)).where(
                        ConfidenceChange.team_id == task.team_id,
                        ConfidenceChange.hypothesis_id.in_(hypothesis_ids),
                    )
                )
                or 0
            )
            confidence_changes = list(
                session.scalars(
                    select(ConfidenceChange)
                    .where(
                        ConfidenceChange.team_id == task.team_id,
                        ConfidenceChange.hypothesis_id.in_(hypothesis_ids),
                    )
                    .order_by(
                        ConfidenceChange.created_at.desc(),
                        ConfidenceChange.transition_ordinal.desc().nullslast(),
                        ConfidenceChange.id.desc(),
                    )
                    .limit(V2_MAX_CONFIDENCE_CHANGES)
                )
            )
        confidence_changes.sort(
            key=lambda row: (
                row.created_at,
                row.transition_ordinal
                if row.transition_ordinal is not None else -1,
                row.id,
            )
        )
        confidence_documents = [
            {
                "id": str(row.id),
                "hypothesis_id": str(row.hypothesis_id),
                "from_confidence": row.from_confidence,
                "to_confidence": row.to_confidence,
                "cause_kind": row.cause_kind,
                "evidence_link_id": (
                    str(row.evidence_link_id)
                    if row.evidence_link_id is not None else None
                ),
                "team_revision": row.team_revision,
                "transition_ordinal": row.transition_ordinal,
                "created_at": _utc(row.created_at),
            }
            for row in confidence_changes
        ]
        confidence_changes_truncated = (
            len(confidence_changes) < total_confidence_change_count
        )

        total_matched_signal_count = int(
            session.scalar(
                select(func.count(SignalDisposition.id)).where(
                    SignalDisposition.team_id == team.id,
                    SignalDisposition.thread_id == thread.id,
                    SignalDisposition.disposition == "matched",
                    *(
                        [SignalDisposition.signal_id != request.signal_id]
                        if request.signal_id is not None else []
                    ),
                )
            )
            or 0
        )
        matched_signal_ids = list(
            session.scalars(
                select(SignalDisposition.signal_id)
                .where(
                    SignalDisposition.team_id == team.id,
                    SignalDisposition.thread_id == thread.id,
                    SignalDisposition.disposition == "matched",
                    *(
                        [SignalDisposition.signal_id != request.signal_id]
                        if request.signal_id is not None else []
                    ),
                )
                .order_by(
                    SignalDisposition.created_at.desc(),
                    SignalDisposition.id.desc(),
                )
                .limit(V2_MAX_INCOMING_SIGNALS + 1)
            )
        )
        total_incoming_signal_count = (
            total_matched_signal_count + (1 if request.signal_id is not None else 0)
        )
        incoming_candidates: list[tuple[Signal, str]] = []
        if request.signal_id is not None:
            requested_signal = session.get(Signal, request.signal_id)
            if requested_signal is None or requested_signal.domain != team.domain:
                raise UpdateThreadContextError(
                    "update_thread_signal_team_mismatch"
                )
            incoming_candidates.append((requested_signal, "request"))
        for signal_id in matched_signal_ids:
            signal = session.get(Signal, signal_id)
            if signal is None or signal.domain != team.domain:
                raise UpdateThreadContextError(
                    "update_thread_signal_team_mismatch"
                )
            incoming_candidates.append((signal, "triage_matched"))

        incoming_signals: list[dict[str, Any]] = []
        incoming_signal_ids: list[str] = []
        incoming_signal_hashes: dict[str, str] = {}
        incoming_signal_characters: list[int] = []
        remaining_characters = V2_MAX_TOTAL_SIGNAL_CHARACTERS
        incoming_signals_truncated = (
            len(incoming_candidates) < total_incoming_signal_count
        )
        for signal, selection_source in incoming_candidates:
            if len(incoming_signals) >= V2_MAX_INCOMING_SIGNALS:
                incoming_signals_truncated = True
                break
            limit = min(
                V2_MAX_SIGNAL_TEXT_CHARACTERS,
                remaining_characters,
            )
            if limit <= 0:
                incoming_signals_truncated = True
                break
            try:
                raw = self._snapshot_store.read(signal.snapshot_ref)
            except SnapshotIntegrityError as error:
                raise UpdateThreadContextError(
                    "update_thread_signal_snapshot_integrity_failure"
                ) from error
            actual_hash = "sha256:" + hashlib.sha256(raw).hexdigest()
            if actual_hash != signal.content_hash:
                raise UpdateThreadContextError(
                    "update_thread_signal_snapshot_hash_mismatch"
                )
            try:
                full_text = raw.decode("utf-8")
            except UnicodeDecodeError as error:
                raise UpdateThreadContextError(
                    "update_thread_signal_snapshot_not_utf8"
                ) from error
            excerpt = full_text[:limit]
            signal_truncated = len(excerpt) < len(full_text)
            incoming_signals_truncated = (
                incoming_signals_truncated or signal_truncated
            )
            included = len(excerpt)
            incoming_signals.append(
                {
                    "signal_id": str(signal.id),
                    "origin_url": signal.origin_url,
                    "source_type": signal.source_type,
                    "fetched_at": _utc(signal.fetched_at),
                    "snapshot_ref": signal.snapshot_ref,
                    "snapshot_hash": signal.content_hash,
                    "text": excerpt,
                    "truncated": signal_truncated,
                    "total_characters": len(full_text),
                    "included_characters": included,
                    "selection_source": selection_source,
                }
            )
            incoming_signal_ids.append(str(signal.id))
            incoming_signal_hashes[str(signal.id)] = signal.content_hash
            incoming_signal_characters.append(included)
            remaining_characters -= included
        if len(incoming_signals) < total_incoming_signal_count:
            incoming_signals_truncated = True

        experience_documents: list[dict[str, Any]] = []
        for passage in team_experience_passages:
            try:
                validate_team_experience_passage(
                    session,
                    team_id=team.id,
                    passage=passage,
                    now_utc=assembled_at,
                )
            except TaskContextError as error:
                raise UpdateThreadContextError(error.reason) from error
            experience_documents.append(
                {
                    "knowledge_item_id": str(passage.knowledge_item_id),
                    "knowledge_item_version": passage.knowledge_item_version,
                    "content_hash": passage.content_hash,
                    "origin_learning_change_id": str(
                        passage.origin_learning_change_id
                    ),
                    "current_learning_change_id": str(
                        passage.current_learning_change_id
                    ),
                    "content_hash_scheme": passage.content_hash_scheme,
                    "chunk_id": str(passage.chunk_id),
                    "chunk_index": passage.chunk_index,
                    "chunk_hash": passage.chunk_hash,
                    "text": passage.text,
                    "score": float(passage.score),
                }
            )

        request_event = session.scalar(
            select(Event).where(
                Event.task_id == task.id,
                Event.type == REQUEST_EVENT_TYPE,
            )
        )
        if request_event is None:
            raise UpdateThreadContextError("update_thread_request_event_missing")
        team_experience_query_hash = (
            "sha256:" + hashlib.sha256(retrieval_query.encode("utf-8")).hexdigest()
            if retrieval_query is not None else None
        )
        manifest: dict[str, Any] = {
            "schema_version": CONTEXT_SCHEMA_VERSION_V2,
            "task_id": str(task.id),
            "team_id": str(task.team_id),
            "thread_id": str(thread.id),
            "attempt": attempt,
            "policy_version": task.policy_version,
            "request_event_id": str(request_event.id),
            "assembled_at": _utc(assembled_at),
            "hypothesis_ids": [str(item.id) for item in hypotheses],
            "evidence_link_ids": [item["id"] for item in evidence_documents],
            "source_snapshot_refs": sorted(source_snapshots),
            "source_snapshot_hashes": {
                reference: source_snapshots[reference]["snapshot_hash"]
                for reference in sorted(source_snapshots)
            },
            "evidence_characters": selected_characters,
            "total_evidence_link_count": total_evidence_link_count,
            "evidence_links_truncated": evidence_links_truncated,
            "confidence_change_ids": [item["id"] for item in confidence_documents],
            "total_confidence_change_count": total_confidence_change_count,
            "confidence_changes_truncated": confidence_changes_truncated,
            "incoming_signal_ids": incoming_signal_ids,
            "incoming_signal_hashes": incoming_signal_hashes,
            "incoming_signal_characters": incoming_signal_characters,
            "total_incoming_signal_count": total_incoming_signal_count,
            "incoming_signals_truncated": incoming_signals_truncated,
            "team_experience_chunk_ids": [
                item["chunk_id"] for item in experience_documents
            ],
            "team_experience_item_ids": sorted({
                item["knowledge_item_id"] for item in experience_documents
            }),
            "team_experience_query_hash": team_experience_query_hash,
            "team_experience_truncated": team_experience_truncated,
        }
        document: dict[str, Any] = {
            "schema_version": CONTEXT_SCHEMA_VERSION_V2,
            "task": {
                "id": str(task.id),
                "type": task.task_type,
                "team_id": str(task.team_id),
                "thread_id": str(thread.id),
                "attempt": attempt,
                "policy_version": task.policy_version,
            },
            "team": {"id": str(team.id), "domain": team.domain},
            "thread": {
                "id": str(thread.id),
                "domain": thread.domain,
                "title": thread.title,
                "status": thread.status,
                "created_at": _utc(thread.created_at),
                "last_updated_at": _utc(thread.last_updated_at),
            },
            "policy": {
                "version": policy.version,
                "schema_version": policy.schema_version,
                "rules": policy.rules,
            },
            "hypotheses": [
                {
                    "id": str(item.id),
                    "statement": item.statement,
                    "status": item.status,
                    "confidence": item.confidence,
                    "created_at": _utc(item.created_at),
                    "last_touched_at": _utc(item.last_touched_at),
                }
                for item in hypotheses
            ],
            "evidence_links": evidence_documents,
            "confidence_changes": confidence_documents,
            "incoming_signals": incoming_signals,
            "team_experience": experience_documents,
            "source_snapshots": ordered_snapshots,
            "manifest": manifest,
        }
        snapshot_bytes = _canonical_json(document)
        content_hash = "sha256:" + hashlib.sha256(snapshot_bytes).hexdigest()
        return manifest, document, snapshot_bytes, content_hash

    @staticmethod
    def _load_evidence_links(
        session: Session, team_id: UUID, hypothesis_ids: list[UUID]
    ) -> list[EvidenceLink]:
        if not hypothesis_ids:
            return []
        links = list(
            session.scalars(
                select(EvidenceLink)
                .where(
                    EvidenceLink.team_id == team_id,
                    EvidenceLink.subject_kind == "hypothesis",
                    EvidenceLink.hypothesis_id.in_(hypothesis_ids),
                )
                .order_by(
                    EvidenceLink.hypothesis_id,
                    EvidenceLink.created_at,
                    EvidenceLink.id,
                )
                .limit(MAX_EVIDENCE_LINKS + 1)
            )
        )
        if len(links) > MAX_EVIDENCE_LINKS:
            raise UpdateThreadContextError(
                "update_thread_evidence_link_bound_exceeded"
            )
        return links

    def _build_context_document(
        self,
        session: Session,
        task: Task,
        team: Team,
        thread: Thread,
        policy: TeamPolicy,
        attempt: int,
        assembled_at: datetime,
        hypotheses: list[Hypothesis],
        links: list[EvidenceLink],
    ) -> tuple[dict[str, Any], dict[str, Any], bytes, str]:
        hypothesis_ids = [item.id for item in hypotheses]
        source_snapshots: dict[str, dict[str, str]] = {}
        source_snapshot_texts: dict[str, str] = {}
        evidence_documents: list[dict[str, Any]] = []
        evidence_characters = 0

        active_hypothesis_ids = set(hypothesis_ids)
        for link in links:
            if link.hypothesis_id not in active_hypothesis_ids:
                raise UpdateThreadContextError(
                    "update_thread_evidence_hypothesis_mismatch"
                )
            reference, expected_hash = self._source_snapshot(
                session, team, link
            )
            if (
                link.snapshot_ref != reference
                or link.snapshot_hash != expected_hash
            ):
                raise UpdateThreadContextError(
                    "update_thread_evidence_snapshot_stale"
                )

            snapshot = source_snapshots.get(reference)
            if snapshot is None:
                try:
                    raw = self._snapshot_store.read(reference)
                except SnapshotIntegrityError as error:
                    raise UpdateThreadContextError(
                        "update_thread_source_snapshot_integrity_failure"
                    ) from error
                actual_hash = "sha256:" + hashlib.sha256(raw).hexdigest()
                if actual_hash != expected_hash:
                    raise UpdateThreadContextError(
                        "update_thread_source_snapshot_hash_mismatch"
                    )
                try:
                    source_text = raw.decode("utf-8")
                except UnicodeDecodeError as error:
                    raise UpdateThreadContextError(
                        "update_thread_source_snapshot_not_utf8"
                    ) from error
                source_snapshot_texts[reference] = source_text
                snapshot = {
                    "snapshot_ref": reference,
                    "snapshot_hash": expected_hash,
                }
                source_snapshots[reference] = snapshot

            source_text = source_snapshot_texts[reference]
            quote = link.quote_text
            if (
                (
                    quote is None
                    and (
                        link.quote_start is not None
                        or link.quote_end is not None
                    )
                )
                or (
                    quote is not None
                    and (
                        link.quote_start is None or link.quote_end is None
                    )
                )
            ):
                raise UpdateThreadContextError(
                    "update_thread_evidence_quote_shape_invalid"
                )
            if quote is not None and (
                not quote
                or link.quote_start is None
                or link.quote_end is None
                or link.quote_start < 0
                or link.quote_end <= link.quote_start
                or link.quote_end > len(source_text)
                or source_text[link.quote_start:link.quote_end] != quote
            ):
                raise UpdateThreadContextError(
                    "update_thread_evidence_quote_mismatch"
                )
            if quote is not None:
                evidence_characters += len(quote)
                if evidence_characters > MAX_EVIDENCE_CHARACTERS:
                    raise UpdateThreadContextError(
                        "update_thread_evidence_character_bound_exceeded"
                    )

            evidence_documents.append(
                {
                    "id": str(link.id),
                    "hypothesis_id": str(link.hypothesis_id),
                    "source_kind": link.source_kind,
                    "signal_id": str(link.signal_id) if link.signal_id else None,
                    "outcome_id": (
                        str(link.outcome_id) if link.outcome_id else None
                    ),
                    "stance": link.stance,
                    "snapshot_ref": reference,
                    "snapshot_hash": expected_hash,
                    "quote_text": quote,
                    "quote_start": link.quote_start,
                    "quote_end": link.quote_end,
                    "created_at": _utc(link.created_at),
                }
            )

        if len(source_snapshots) > MAX_SOURCE_SNAPSHOTS:
            raise UpdateThreadContextError(
                "update_thread_snapshot_bound_exceeded"
            )

        ordered_snapshots = [
            source_snapshots[reference]
            for reference in sorted(source_snapshots)
        ]
        request_event = session.scalar(
            select(Event).where(
                Event.task_id == task.id,
                Event.type == REQUEST_EVENT_TYPE,
            )
        )
        if request_event is None:
            raise UpdateThreadContextError("update_thread_request_event_missing")

        manifest: dict[str, Any] = {
            "schema_version": CONTEXT_SCHEMA_VERSION,
            "task_id": str(task.id),
            "team_id": str(task.team_id),
            "thread_id": str(thread.id),
            "attempt": attempt,
            "policy_version": task.policy_version,
            "request_event_id": str(request_event.id),
            "assembled_at": _utc(assembled_at),
            "hypothesis_ids": [str(item.id) for item in hypotheses],
            "evidence_link_ids": [item["id"] for item in evidence_documents],
            "source_snapshot_refs": sorted(source_snapshots),
            "source_snapshot_hashes": {
                reference: source_snapshots[reference]["snapshot_hash"]
                for reference in sorted(source_snapshots)
            },
            "evidence_characters": evidence_characters,
        }
        document: dict[str, Any] = {
            "schema_version": CONTEXT_SCHEMA_VERSION,
            "task": {
                "id": str(task.id),
                "type": task.task_type,
                "team_id": str(task.team_id),
                "thread_id": str(thread.id),
                "attempt": attempt,
                "policy_version": task.policy_version,
            },
            "team": {"id": str(team.id), "domain": team.domain},
            "thread": {
                "id": str(thread.id),
                "domain": thread.domain,
                "title": thread.title,
                "status": thread.status,
                "created_at": _utc(thread.created_at),
                "last_updated_at": _utc(thread.last_updated_at),
            },
            "policy": {
                "version": policy.version,
                "schema_version": policy.schema_version,
                "rules": policy.rules,
            },
            "hypotheses": [
                {
                    "id": str(item.id),
                    "statement": item.statement,
                    "status": item.status,
                    "confidence": item.confidence,
                    "created_at": _utc(item.created_at),
                    "last_touched_at": _utc(item.last_touched_at),
                }
                for item in hypotheses
            ],
            "evidence_links": evidence_documents,
            "source_snapshots": ordered_snapshots,
            "manifest": manifest,
        }
        snapshot_bytes = _canonical_json(document)
        content_hash = "sha256:" + hashlib.sha256(snapshot_bytes).hexdigest()
        return manifest, document, snapshot_bytes, content_hash

    def verify_context(
        self, context: AssembledUpdateThreadContext
    ) -> AssembledUpdateThreadContext:
        """Reload and verify the exact durable Context before provider use."""
        if self._session_factory is None:
            raise UpdateThreadContextError(
                "update_thread_context_session_factory_required"
            )
        if not isinstance(context, AssembledUpdateThreadContext) or not isinstance(
            context.task_id, UUID
        ):
            raise UpdateThreadContextError(
                "update_thread_context_identity_invalid"
            )
        with self._session_factory.begin() as session:
            try:
                task: Task | None = CanonicalLockCoordinator(session).lock_task(
                    context.task_id
                )
            except LockAcquisitionError as error:
                if str(error) == "task_not_found":
                    task = None
                else:
                    raise
            return self.verify_context_in_session(session, task, context)

    def verify_context_in_session(
        self,
        session: Session,
        task: Task | None,
        context: AssembledUpdateThreadContext,
    ) -> AssembledUpdateThreadContext:
        """Verify Context identity and bytes inside an existing transaction.

        The returned object is reconstructed from the content-addressed
        Snapshot, not from the caller's mutable in-memory dictionaries.
        """
        if (
            not isinstance(context, AssembledUpdateThreadContext)
            or isinstance(context.attempt, bool)
            or not isinstance(context.attempt, int)
            or context.attempt < 1
        ):
            raise UpdateThreadContextError("update_thread_context_identity_invalid")
        if (
            task is None
            or task.id != context.task_id
            or task.status not in {"running", "done", "failed"}
            or task.attempt_count != context.attempt
        ):
            raise UpdateThreadContextError(
                "update_thread_task_attempt_not_current"
            )
        try:
            request = validate_update_thread_task_request(session, task)
        except UpdateThreadTaskError as error:
            raise UpdateThreadContextError(error.reason) from error

        verified = self._prior_context(
            session, task, request, context.attempt
        )
        if verified is None:
            raise UpdateThreadContextError(
                "update_thread_context_event_missing"
            )
        if (
            verified.event_id != context.event_id
            or verified.snapshot_ref != context.snapshot_ref
            or verified.content_hash != context.content_hash
            or verified.task_id != context.task_id
            or verified.team_id != context.team_id
            or verified.thread_id != context.thread_id
            or verified.attempt != context.attempt
        ):
            raise UpdateThreadContextError(
                "update_thread_context_identity_mismatch"
            )
        return verified

    @staticmethod
    def _source_snapshot(
        session: Session, team: Team, link: EvidenceLink
    ) -> tuple[str, str]:
        if link.source_kind == "signal":
            if link.signal_id is None or link.outcome_id is not None:
                raise UpdateThreadContextError("update_thread_signal_reference_invalid")
            source = session.get(Signal, link.signal_id)
            if source is None or source.domain != team.domain:
                raise UpdateThreadContextError("update_thread_signal_team_mismatch")
            return source.snapshot_ref, source.content_hash

        if link.source_kind == "outcome":
            if link.outcome_id is None or link.signal_id is not None:
                raise UpdateThreadContextError(
                    "update_thread_outcome_reference_invalid"
                )
            outcome_source = session.get(Outcome, link.outcome_id)
            if (
                outcome_source is None
                or outcome_source.team_id != team.id
                or outcome_source.observation_snapshot_ref is None
                or outcome_source.observation_hash is None
            ):
                raise UpdateThreadContextError("update_thread_outcome_team_mismatch")
            return (
                outcome_source.observation_snapshot_ref,
                outcome_source.observation_hash,
            )

        raise UpdateThreadContextError("update_thread_source_kind_invalid")


    def _prior_context_v2(
        self,
        *,
        session: Session,
        task: Task,
        request: UpdateThreadTaskEnvelope,
        attempt: int,
        event: Event,
        payload: dict[str, Any],
        document: Any,
        request_event_id: UUID | None,
    ) -> AssembledUpdateThreadContext:
        manifest = payload.get("manifest")
        expected_document_keys = {
            "schema_version",
            "task",
            "team",
            "thread",
            "policy",
            "hypotheses",
            "evidence_links",
            "confidence_changes",
            "incoming_signals",
            "team_experience",
            "source_snapshots",
            "manifest",
        }
        expected_manifest_keys = {
            "schema_version",
            "task_id",
            "team_id",
            "thread_id",
            "attempt",
            "policy_version",
            "request_event_id",
            "assembled_at",
            "hypothesis_ids",
            "evidence_link_ids",
            "source_snapshot_refs",
            "source_snapshot_hashes",
            "evidence_characters",
            "total_evidence_link_count",
            "evidence_links_truncated",
            "confidence_change_ids",
            "total_confidence_change_count",
            "confidence_changes_truncated",
            "incoming_signal_ids",
            "incoming_signal_hashes",
            "incoming_signal_characters",
            "total_incoming_signal_count",
            "incoming_signals_truncated",
            "team_experience_chunk_ids",
            "team_experience_item_ids",
            "team_experience_query_hash",
            "team_experience_truncated",
        }

        def uuid_text(value: Any) -> bool:
            if not isinstance(value, str):
                return False
            try:
                return str(UUID(value)) == value
            except ValueError:
                return False

        def hash_text(value: Any) -> bool:
            return isinstance(value, str) and bool(
                re.fullmatch(r"sha256:[0-9a-f]{64}", value)
            )

        def timestamp_text(value: Any) -> bool:
            return isinstance(value, str) and bool(value)

        def string_list(value: Any, *, ids: bool = False) -> bool:
            return isinstance(value, list) and all(
                uuid_text(item) if ids else isinstance(item, str)
                for item in value
            )

        try:
            manifest_matches = (
                isinstance(document, dict)
                and isinstance(document.get("manifest"), dict)
                and isinstance(manifest, dict)
                and _canonical_json(document["manifest"]) == _canonical_json(manifest)
            )
        except (TypeError, ValueError):
            manifest_matches = False

        if (
            not isinstance(document, dict)
            or set(document) != expected_document_keys
            or document.get("schema_version") != CONTEXT_SCHEMA_VERSION_V2
            or not isinstance(manifest, dict)
            or set(manifest) != expected_manifest_keys
            or not manifest_matches
            or not isinstance(payload.get("snapshot_ref"), str)
            or not isinstance(payload.get("content_hash"), str)
            or not hash_text(payload.get("content_hash"))
            or request_event_id is None
        ):
            raise UpdateThreadContextError("update_thread_context_manifest_corrupt")

        task_doc = document["task"]
        team_doc = document["team"]
        thread_doc = document["thread"]
        policy_doc = document["policy"]
        hypotheses = document["hypotheses"]
        evidence_links = document["evidence_links"]
        confidence_changes = document["confidence_changes"]
        incoming_signals = document["incoming_signals"]
        team_experience = document["team_experience"]
        source_snapshots = document["source_snapshots"]

        if (
            not isinstance(task_doc, dict)
            or set(task_doc) != {
                "id", "type", "team_id", "thread_id", "attempt", "policy_version"
            }
            or task_doc.get("id") != str(task.id)
            or task_doc.get("type") != task.task_type
            or task_doc.get("team_id") != str(task.team_id)
            or task_doc.get("thread_id") != str(request.thread_id)
            or not _is_exact_int(task_doc.get("attempt"))
            or task_doc.get("attempt") != attempt
            or not _is_exact_int(task_doc.get("policy_version"))
            or task_doc.get("policy_version") != task.policy_version
            or not isinstance(team_doc, dict)
            or set(team_doc) != {"id", "domain"}
            or team_doc.get("id") != str(task.team_id)
            or not isinstance(team_doc.get("domain"), str)
            or not isinstance(thread_doc, dict)
            or set(thread_doc) != {
                "id", "domain", "title", "status", "created_at", "last_updated_at"
            }
            or thread_doc.get("id") != str(request.thread_id)
            or not all(
                isinstance(thread_doc.get(key), str)
                for key in ("domain", "title", "status")
            )
            or not timestamp_text(thread_doc.get("created_at"))
            or not timestamp_text(thread_doc.get("last_updated_at"))
            or not isinstance(policy_doc, dict)
            or set(policy_doc) != {"version", "schema_version", "rules"}
            or not _is_exact_int(policy_doc.get("version"))
            or policy_doc.get("version") != task.policy_version
            or not _is_exact_int(policy_doc.get("schema_version"))
            or not isinstance(policy_doc.get("rules"), dict)
        ):
            raise UpdateThreadContextError("update_thread_context_manifest_corrupt")

        if (
            not isinstance(hypotheses, list)
            or len(hypotheses) > V2_MAX_HYPOTHESES
            or not isinstance(evidence_links, list)
            or len(evidence_links) > V2_MAX_EVIDENCE_LINKS
            or not isinstance(confidence_changes, list)
            or len(confidence_changes) > V2_MAX_CONFIDENCE_CHANGES
            or not isinstance(incoming_signals, list)
            or len(incoming_signals) > V2_MAX_INCOMING_SIGNALS
            or not isinstance(team_experience, list)
            or len(team_experience) > V2_MAX_TEAM_EXPERIENCE_PASSAGES
            or not isinstance(source_snapshots, list)
        ):
            raise UpdateThreadContextError("update_thread_context_manifest_corrupt")

        for item in hypotheses:
            if (
                not isinstance(item, dict)
                or set(item) != {
                    "id", "statement", "status", "confidence",
                    "created_at", "last_touched_at"
                }
                or not uuid_text(item.get("id"))
                or not isinstance(item.get("statement"), str)
                or not item["statement"]
                or item.get("status") != "active"
                or item.get("confidence") not in {"low", "moderate", "high"}
                or not timestamp_text(item.get("created_at"))
                or not timestamp_text(item.get("last_touched_at"))
            ):
                raise UpdateThreadContextError(
                    "update_thread_context_manifest_corrupt"
                )

        for item in evidence_links:
            if (
                not isinstance(item, dict)
                or set(item) != {
                    "id", "hypothesis_id", "source_kind", "signal_id",
                    "outcome_id", "stance", "snapshot_ref", "snapshot_hash",
                    "quote_text", "quote_start", "quote_end", "created_at"
                }
                or not uuid_text(item.get("id"))
                or not uuid_text(item.get("hypothesis_id"))
                or item.get("source_kind") not in {"signal", "outcome"}
                or (
                    item.get("signal_id") is not None
                    and not uuid_text(item.get("signal_id"))
                )
                or (
                    item.get("outcome_id") is not None
                    and not uuid_text(item.get("outcome_id"))
                )
                or item.get("stance") not in {"supports", "challenges", "mentions"}
                or not isinstance(item.get("snapshot_ref"), str)
                or not hash_text(item.get("snapshot_hash"))
                or (
                    item.get("quote_text") is None
                    and (
                        item.get("quote_start") is not None
                        or item.get("quote_end") is not None
                    )
                )
                or (
                    item.get("quote_text") is not None
                    and (
                        not isinstance(item.get("quote_text"), str)
                        or not item.get("quote_text")
                        or not _is_exact_int(item.get("quote_start"))
                        or not _is_exact_int(item.get("quote_end"))
                        or item["quote_start"] < 0
                        or item["quote_end"] <= item["quote_start"]
                    )
                )
                or not timestamp_text(item.get("created_at"))
            ):
                raise UpdateThreadContextError(
                    "update_thread_context_manifest_corrupt"
                )

        for item in confidence_changes:
            if (
                not isinstance(item, dict)
                or set(item) != {
                    "id", "hypothesis_id", "from_confidence", "to_confidence",
                    "cause_kind", "evidence_link_id", "team_revision",
                    "transition_ordinal", "created_at"
                }
                or not uuid_text(item.get("id"))
                or not uuid_text(item.get("hypothesis_id"))
                or item.get("from_confidence") not in {"low", "moderate", "high"}
                or item.get("to_confidence") not in {"low", "moderate", "high"}
                or item.get("cause_kind") not in {"evidence", "decay"}
                or (
                    item.get("evidence_link_id") is not None
                    and not uuid_text(item.get("evidence_link_id"))
                )
                or not _is_exact_int(item.get("team_revision"))
                or item["team_revision"] < 0
                or (
                    item.get("transition_ordinal") is not None
                    and (
                        not _is_exact_int(item.get("transition_ordinal"))
                        or item["transition_ordinal"] < 1
                    )
                )
                or not timestamp_text(item.get("created_at"))
            ):
                raise UpdateThreadContextError(
                    "update_thread_context_manifest_corrupt"
                )

        signal_character_total = 0
        for item in incoming_signals:
            if (
                not isinstance(item, dict)
                or set(item) != {
                    "signal_id", "origin_url", "source_type", "fetched_at",
                    "snapshot_ref", "snapshot_hash", "text", "truncated",
                    "total_characters", "included_characters", "selection_source"
                }
                or not uuid_text(item.get("signal_id"))
                or not isinstance(item.get("origin_url"), str)
                or not isinstance(item.get("source_type"), str)
                or not timestamp_text(item.get("fetched_at"))
                or not isinstance(item.get("snapshot_ref"), str)
                or not hash_text(item.get("snapshot_hash"))
                or not isinstance(item.get("text"), str)
                or type(item.get("truncated")) is not bool
                or not _is_exact_int(item.get("total_characters"))
                or item["total_characters"] < 0
                or not _is_exact_int(item.get("included_characters"))
                or item["included_characters"] != len(item["text"])
                or item["included_characters"] > item["total_characters"]
                or item.get("selection_source") not in {"request", "triage_matched"}
                or item["truncated"]
                != (item["included_characters"] < item["total_characters"])
            ):
                raise UpdateThreadContextError(
                    "update_thread_context_manifest_corrupt"
                )
            signal_character_total += item["included_characters"]
        if signal_character_total > V2_MAX_TOTAL_SIGNAL_CHARACTERS:
            raise UpdateThreadContextError("update_thread_context_manifest_corrupt")

        experience_character_total = 0
        for item in team_experience:
            if (
                not isinstance(item, dict)
                or set(item) != {
                    "knowledge_item_id", "knowledge_item_version", "content_hash",
                    "origin_learning_change_id", "current_learning_change_id",
                    "content_hash_scheme", "chunk_id", "chunk_index", "chunk_hash",
                    "text", "score"
                }
                or not uuid_text(item.get("knowledge_item_id"))
                or not _is_exact_int(item.get("knowledge_item_version"))
                or item["knowledge_item_version"] < 1
                or not hash_text(item.get("content_hash"))
                or not uuid_text(item.get("origin_learning_change_id"))
                or not uuid_text(item.get("current_learning_change_id"))
                or not isinstance(item.get("content_hash_scheme"), str)
                or not uuid_text(item.get("chunk_id"))
                or not _is_exact_int(item.get("chunk_index"))
                or item["chunk_index"] < 0
                or not hash_text(item.get("chunk_hash"))
                or not isinstance(item.get("text"), str)
                or not item["text"]
                or isinstance(item.get("score"), bool)
                or not isinstance(item.get("score"), (int, float))
                or not math.isfinite(item["score"])
                or item["score"] < 0
            ):
                raise UpdateThreadContextError(
                    "update_thread_context_manifest_corrupt"
                )
            experience_character_total += len(item["text"])
        if experience_character_total > V2_MAX_TEAM_EXPERIENCE_CHARACTERS:
            raise UpdateThreadContextError("update_thread_context_manifest_corrupt")

        for item in source_snapshots:
            if (
                not isinstance(item, dict)
                or set(item) != {"snapshot_ref", "snapshot_hash"}
                or not isinstance(item.get("snapshot_ref"), str)
                or not hash_text(item.get("snapshot_hash"))
            ):
                raise UpdateThreadContextError(
                    "update_thread_context_manifest_corrupt"
                )

        evidence_characters = sum(
            len(item["quote_text"])
            for item in evidence_links if item["quote_text"] is not None
        )
        source_refs = [item["snapshot_ref"] for item in source_snapshots]
        source_hashes = {
            item["snapshot_ref"]: item["snapshot_hash"] for item in source_snapshots
        }
        evidence_ids = [item["id"] for item in evidence_links]
        confidence_ids = [item["id"] for item in confidence_changes]
        signal_ids = [item["signal_id"] for item in incoming_signals]
        experience_chunk_ids = [item["chunk_id"] for item in team_experience]
        experience_item_ids = sorted({
            item["knowledge_item_id"] for item in team_experience
        })

        if (
            manifest.get("schema_version") != CONTEXT_SCHEMA_VERSION_V2
            or manifest.get("task_id") != str(task.id)
            or manifest.get("team_id") != str(task.team_id)
            or manifest.get("thread_id") != str(request.thread_id)
            or not _is_exact_int(manifest.get("attempt"))
            or manifest["attempt"] != attempt
            or not _is_exact_int(manifest.get("policy_version"))
            or manifest["policy_version"] != task.policy_version
            or manifest.get("request_event_id") != str(request_event_id)
            or not timestamp_text(manifest.get("assembled_at"))
            or not string_list(manifest.get("hypothesis_ids"), ids=True)
            or manifest["hypothesis_ids"]
            != [item["id"] for item in hypotheses]
            or not string_list(manifest.get("evidence_link_ids"), ids=True)
            or manifest["evidence_link_ids"] != evidence_ids
            or not string_list(manifest.get("source_snapshot_refs"))
            or manifest["source_snapshot_refs"] != sorted(source_refs)
            or not isinstance(manifest.get("source_snapshot_hashes"), dict)
            or manifest["source_snapshot_hashes"] != source_hashes
            or not _is_exact_int(manifest.get("evidence_characters"))
            or manifest["evidence_characters"] != evidence_characters
            or evidence_characters > V2_MAX_EVIDENCE_CHARACTERS
            or not _is_exact_int(manifest.get("total_evidence_link_count"))
            or manifest["total_evidence_link_count"] < len(evidence_links)
            or type(manifest.get("evidence_links_truncated")) is not bool
            or manifest["evidence_links_truncated"]
            != (len(evidence_links) < manifest["total_evidence_link_count"])
            or not string_list(manifest.get("confidence_change_ids"), ids=True)
            or manifest["confidence_change_ids"] != confidence_ids
            or not _is_exact_int(manifest.get("total_confidence_change_count"))
            or manifest["total_confidence_change_count"] < len(confidence_changes)
            or type(manifest.get("confidence_changes_truncated")) is not bool
            or manifest["confidence_changes_truncated"]
            != (len(confidence_changes) < manifest["total_confidence_change_count"])
            or not string_list(manifest.get("incoming_signal_ids"), ids=True)
            or manifest["incoming_signal_ids"] != signal_ids
            or not isinstance(manifest.get("incoming_signal_hashes"), dict)
            or manifest["incoming_signal_hashes"]
            != {
                item["signal_id"]: item["snapshot_hash"]
                for item in incoming_signals
            }
            or not isinstance(manifest.get("incoming_signal_characters"), list)
            or manifest["incoming_signal_characters"]
            != [item["included_characters"] for item in incoming_signals]
            or not _is_exact_int(manifest.get("total_incoming_signal_count"))
            or manifest["total_incoming_signal_count"] < len(incoming_signals)
            or type(manifest.get("incoming_signals_truncated")) is not bool
            or (
                len(incoming_signals) < manifest["total_incoming_signal_count"]
                and not manifest["incoming_signals_truncated"]
            )
            or not string_list(manifest.get("team_experience_chunk_ids"), ids=True)
            or manifest["team_experience_chunk_ids"] != experience_chunk_ids
            or not string_list(manifest.get("team_experience_item_ids"), ids=True)
            or manifest["team_experience_item_ids"] != experience_item_ids
            or (
                manifest.get("team_experience_query_hash") is not None
                and not hash_text(manifest.get("team_experience_query_hash"))
            )
            or type(manifest.get("team_experience_truncated")) is not bool
        ):
            raise UpdateThreadContextError("update_thread_context_manifest_corrupt")

        return AssembledUpdateThreadContext(
            task_id=task.id,
            team_id=task.team_id,
            thread_id=request.thread_id,
            attempt=attempt,
            snapshot_ref=payload["snapshot_ref"],
            content_hash=payload["content_hash"],
            event_id=event.id,
            manifest=manifest,
            document=document,
            replayed=True,
        )

    def _prior_context(
        self,
        session: Session,
        task: Task,
        request: UpdateThreadTaskEnvelope,
        attempt: int
    ) -> AssembledUpdateThreadContext | None:
        events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == task.id,
                    Event.type == CONTEXT_EVENT_TYPE,
                )
            )
        )
        for event in events:
            if (
                not isinstance(event.payload, dict)
                or not _is_exact_int(event.payload.get("attempt"))
                or not 1 <= event.payload["attempt"] <= MAX_ATTEMPTS
            ):
                raise UpdateThreadContextError("update_thread_context_event_corrupt")
        if any(event.payload["attempt"] > attempt for event in events):
            raise UpdateThreadContextError(
                "update_thread_context_event_future_attempt"
            )
        matching = [event for event in events if event.payload["attempt"] == attempt]
        if len(matching) > 1:
            raise UpdateThreadContextError("update_thread_context_event_duplicate")
        if not matching:
            return None

        event = matching[0]
        payload = event.payload
        expected_keys = {
            "schema_version",
            "task_id",
            "team_id",
            "thread_id",
            "attempt",
            "policy_version",
            "snapshot_ref",
            "content_hash",
            "manifest",
        }
        if (
            set(payload) != expected_keys
            or not _is_exact_int(payload.get("schema_version"))
            or payload.get("schema_version") != 1
            or payload.get("task_id") != str(task.id)
            or payload.get("team_id") != str(task.team_id)
            or payload.get("thread_id") != str(request.thread_id)
            or not _is_exact_int(payload.get("attempt"))
            or payload.get("attempt") != attempt
            or not _is_exact_int(payload.get("policy_version"))
            or payload.get("policy_version") != task.policy_version
            or not isinstance(payload.get("snapshot_ref"), str)
            or not isinstance(payload.get("content_hash"), str)
            or not isinstance(payload.get("manifest"), dict)
        ):
            raise UpdateThreadContextError("update_thread_context_event_corrupt")

        try:
            snapshot_bytes = self._snapshot_store.read(payload["snapshot_ref"])
        except SnapshotIntegrityError as error:
            raise UpdateThreadContextError(
                "update_thread_context_snapshot_integrity_failure"
            ) from error
        actual_hash = "sha256:" + hashlib.sha256(snapshot_bytes).hexdigest()
        if actual_hash != payload["content_hash"]:
            raise UpdateThreadContextError(
                "update_thread_context_snapshot_hash_mismatch"
            )
        try:
            document = json.loads(snapshot_bytes)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise UpdateThreadContextError(
                "update_thread_context_document_corrupt"
            ) from error
        request_event_id = session.scalar(
            select(Event.id).where(
                Event.task_id == task.id,
                Event.type == REQUEST_EVENT_TYPE,
            )
        )
        if isinstance(document, dict):
            document_version = document.get("schema_version")
            if document_version == CONTEXT_SCHEMA_VERSION_V2:
                return self._prior_context_v2(
                    session=session,
                    task=task,
                    request=request,
                    attempt=attempt,
                    event=event,
                    payload=payload,
                    document=document,
                    request_event_id=request_event_id,
                )
            if document_version != CONTEXT_SCHEMA_VERSION:
                raise UpdateThreadContextError(
                    "update_thread_context_manifest_corrupt"
                )
        else:
            raise UpdateThreadContextError(
                "update_thread_context_manifest_corrupt"
            )
        task_document = (
            document.get("task") if isinstance(document, dict) else None
        )
        team_document = (
            document.get("team") if isinstance(document, dict) else None
        )
        thread_document = (
            document.get("thread") if isinstance(document, dict) else None
        )
        policy_document = (
            document.get("policy") if isinstance(document, dict) else None
        )
        snapshot_manifest = (
            document.get("manifest") if isinstance(document, dict) else None
        )
        try:
            manifest_matches = (
                isinstance(snapshot_manifest, dict)
                and _canonical_json(snapshot_manifest)
                == _canonical_json(payload["manifest"])
            )
        except (TypeError, ValueError) as error:
            raise UpdateThreadContextError(
                "update_thread_context_manifest_corrupt"
            ) from error
        if (
            not isinstance(task_document, dict)
            or not isinstance(team_document, dict)
            or not isinstance(thread_document, dict)
            or not isinstance(policy_document, dict)
            or not isinstance(document, dict)
            or set(document)
            != {
                "schema_version",
                "task",
                "team",
                "thread",
                "policy",
                "hypotheses",
                "evidence_links",
                "source_snapshots",
                "manifest",
            }
            or document.get("schema_version") != CONTEXT_SCHEMA_VERSION
            or not manifest_matches
            or set(payload["manifest"])
            != {
                "schema_version",
                "task_id",
                "team_id",
                "thread_id",
                "attempt",
                "policy_version",
                "request_event_id",
                "assembled_at",
                "hypothesis_ids",
                "evidence_link_ids",
                "source_snapshot_refs",
                "source_snapshot_hashes",
                "evidence_characters",
            }
            or payload["manifest"].get("schema_version") != CONTEXT_SCHEMA_VERSION
            or payload["manifest"].get("task_id") != str(task.id)
            or payload["manifest"].get("team_id") != str(task.team_id)
            or payload["manifest"].get("thread_id") != str(request.thread_id)
            or not _is_exact_int(payload["manifest"].get("attempt"))
            or payload["manifest"].get("attempt") != attempt
            or not _is_exact_int(payload["manifest"].get("policy_version"))
            or payload["manifest"].get("policy_version") != task.policy_version
            or payload["manifest"].get("request_event_id") != str(request_event_id)
            or not isinstance(payload["manifest"].get("assembled_at"), str)
            or not isinstance(payload["manifest"].get("hypothesis_ids"), list)
            or not all(
                isinstance(value, str)
                for value in payload["manifest"]["hypothesis_ids"]
            )
            or not isinstance(payload["manifest"].get("evidence_link_ids"), list)
            or not all(
                isinstance(value, str)
                for value in payload["manifest"]["evidence_link_ids"]
            )
            or not isinstance(payload["manifest"].get("source_snapshot_refs"), list)
            or not all(
                isinstance(value, str)
                for value in payload["manifest"]["source_snapshot_refs"]
            )
            or not isinstance(payload["manifest"].get("source_snapshot_hashes"), dict)
            or not all(
                isinstance(key, str) and isinstance(value, str)
                for key, value in payload["manifest"]["source_snapshot_hashes"].items()
            )
            or not _is_exact_int(payload["manifest"].get("evidence_characters"))
            or payload["manifest"]["evidence_characters"] < 0
            or task_document.get("id") != str(task.id)
            or task_document.get("team_id") != str(task.team_id)
            or task_document.get("thread_id") != str(request.thread_id)
            or not _is_exact_int(task_document.get("attempt"))
            or task_document.get("attempt") != attempt
            or not _is_exact_int(task_document.get("policy_version"))
            or task_document.get("policy_version") != task.policy_version
            or team_document.get("id") != str(task.team_id)
            or thread_document.get("id") != str(request.thread_id)
            or not _is_exact_int(policy_document.get("version"))
            or policy_document.get("version") != task.policy_version
            or not _is_exact_int(policy_document.get("schema_version"))
        ):
            raise UpdateThreadContextError("update_thread_context_manifest_corrupt")
        return AssembledUpdateThreadContext(
            task_id=task.id,
            team_id=task.team_id,
            thread_id=request.thread_id,
            attempt=attempt,
            snapshot_ref=payload["snapshot_ref"],
            content_hash=payload["content_hash"],
            event_id=event.id,
            manifest=payload["manifest"],
            document=document,
            replayed=True,
        )
