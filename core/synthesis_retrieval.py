"""Bounded, read-only canonical Signal retrieval for grounded synthesis."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from core.embeddings import EmbeddingSpace
from core.knowledge_index import (
    CHUNK_STEP_CHARACTERS,
    CHUNKING_VERSION,
    HybridKnowledgeRetriever,
    KnowledgeIndexError,
    RetrievedPassage,
    content_hash,
    normalize_source_text,
)
from core.models import (
    ConfidenceChange,
    Event,
    EvidenceLink,
    Hypothesis,
    KnowledgeChunk,
    Outcome,
    Signal,
    SignalDisposition,
    Task,
    Team,
    TeamPolicy,
    Thread,
)
from core.snapshot_store import SnapshotIntegrityError, SnapshotStore

_HEADER_ID_RE = re.compile(r"^\[([A-Za-z][A-Za-z0-9_-]*\d+)\s*\|")
_QUERY_ID_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_])([A-Za-z][A-Za-z0-9_-]*?)(\d+)"
    r"(?:\s*[-\u2013]\s*([A-Za-z][A-Za-z0-9_-]*?)?(\d+))?"
    r"(?![A-Za-z0-9_])"
)

AuthorizationSource = Literal[
    "evidence_link",
    "matched_disposition",
    "both",
    "reviewed_update_thread",
    "multiple",
]
OmissionReason = Literal[
    "policy_unauthorized", "not_indexed", "rank_cutoff", "char_budget_exceeded"
]


class SynthesisRetrievalError(ValueError):
    """A fail-closed, machine-readable grounded-retrieval failure."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.reason_code = reason


def _evidence_source_key(link: EvidenceLink) -> tuple[str, str]:
    if link.signal_id is not None:
        return ("signal", str(link.signal_id))
    if link.outcome_id is not None:
        return ("outcome", str(link.outcome_id))
    return ("evidence", str(link.id))


def _select_bounded_evidence_links(
    all_evidence_rows: Sequence[EvidenceLink],
    confidence_rows: Sequence[ConfidenceChange],
    max_evidence_links: int,
) -> list[EvidenceLink]:
    if len(all_evidence_rows) <= max_evidence_links:
        return list(all_evidence_rows)

    referenced_ids = {
        row.evidence_link_id
        for row in confidence_rows
        if row.evidence_link_id is not None
    }
    selected = [
        link for link in all_evidence_rows if link.id in referenced_ids
    ]
    selected.sort(
        key=lambda link: (link.created_at, link.id),
        reverse=True,
    )
    selected = selected[:max_evidence_links]
    if len(selected) >= max_evidence_links:
        return sorted(selected, key=lambda link: (link.created_at, link.id))

    selected_ids = {link.id for link in selected}
    selected_per_source: dict[tuple[str, str], int] = {}
    for link in selected:
        source_key = _evidence_source_key(link)
        selected_per_source[source_key] = (
            selected_per_source.get(source_key, 0) + 1
        )

    unselected_by_source: dict[tuple[str, str], list[EvidenceLink]] = {}
    latest_by_source: dict[tuple[str, str], tuple[datetime, UUID]] = {}
    for link in all_evidence_rows:
        source_key = _evidence_source_key(link)
        link_order = (link.created_at, link.id)
        if (
            source_key not in latest_by_source
            or link_order > latest_by_source[source_key]
        ):
            latest_by_source[source_key] = link_order
        if link.id not in selected_ids:
            unselected_by_source.setdefault(source_key, []).append(link)

    for links in unselected_by_source.values():
        links.sort(
            key=lambda link: (link.created_at, link.id),
            reverse=True,
        )
    ordered_sources = sorted(
        unselected_by_source,
        key=lambda source_key: (
            latest_by_source[source_key],
            source_key,
        ),
        reverse=True,
    )
    remaining_sources = list(ordered_sources)
    round_cap = 1
    while len(selected) < max_evidence_links and remaining_sources:
        progressed = False
        next_remaining_sources: list[tuple[str, str]] = []
        for source_key in remaining_sources:
            source_links = unselected_by_source[source_key]
            if (
                selected_per_source.get(source_key, 0) < round_cap
                and source_links
            ):
                selected.append(source_links.pop(0))
                selected_per_source[source_key] = (
                    selected_per_source.get(source_key, 0) + 1
                )
                progressed = True
                if len(selected) == max_evidence_links:
                    break
            if source_links:
                next_remaining_sources.append(source_key)
        remaining_sources = next_remaining_sources
        if not remaining_sources:
            break
        if progressed:
            round_cap += 1
        else:
            round_cap = (
                min(selected_per_source.get(key, 0) for key in remaining_sources)
                + 1
            )

    return sorted(selected, key=lambda link: (link.created_at, link.id))


def _require_bounded_int(name: str, value: object, lower: int, upper: int) -> None:
    if type(value) is not int or not lower <= value <= upper:
        raise SynthesisRetrievalError(f"budget_{name}_invalid")


@dataclass(frozen=True)
class SynthesisRetrievalBudget:
    max_signals: int = 6
    max_total_excerpt_chars: int = 12_000
    max_chars_per_signal: int = 2_500
    min_excerpt_chars: int = 200
    max_chunks_per_signal: int = 4
    max_evidence_links: int = 64
    include_matched_dispositions: bool = True
    include_reviewed_update_threads: bool = True

    def __post_init__(self) -> None:
        _require_bounded_int("max_signals", self.max_signals, 1, 16)
        _require_bounded_int(
            "max_total_excerpt_chars", self.max_total_excerpt_chars, 500, 32_000
        )
        _require_bounded_int(
            "max_chars_per_signal", self.max_chars_per_signal, 200, 8_000
        )
        _require_bounded_int(
            "min_excerpt_chars", self.min_excerpt_chars, 1, self.max_chars_per_signal
        )
        _require_bounded_int("max_chunks_per_signal", self.max_chunks_per_signal, 1, 12)
        _require_bounded_int("max_evidence_links", self.max_evidence_links, 1, 256)
        if type(self.include_matched_dispositions) is not bool:
            raise SynthesisRetrievalError(
                "budget_include_matched_dispositions_invalid"
            )
        if type(self.include_reviewed_update_threads) is not bool:
            raise SynthesisRetrievalError(
                "budget_include_reviewed_update_threads_invalid"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_signals": self.max_signals,
            "max_total_excerpt_chars": self.max_total_excerpt_chars,
            "max_chars_per_signal": self.max_chars_per_signal,
            "min_excerpt_chars": self.min_excerpt_chars,
            "max_chunks_per_signal": self.max_chunks_per_signal,
            "max_evidence_links": self.max_evidence_links,
            "include_matched_dispositions": self.include_matched_dispositions,
            "include_reviewed_update_threads": self.include_reviewed_update_threads,
        }


@dataclass(frozen=True)
class SynthesisHypothesis:
    id: UUID
    statement: str
    status: str
    confidence: str
    created_at: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "statement": self.statement,
            "status": self.status,
            "confidence": self.confidence,
            "created_at": self.created_at.isoformat(),
        }


@dataclass(frozen=True)
class SynthesisEvidenceLink:
    id: UUID
    hypothesis_id: UUID
    source_kind: str
    signal_id: UUID | None
    outcome_id: UUID | None
    stance: str
    quote_text: str | None
    quote_start: int | None
    quote_end: int | None
    snapshot_ref: str | None
    snapshot_hash: str | None
    created_at: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "hypothesis_id": str(self.hypothesis_id),
            "source_kind": self.source_kind,
            "signal_id": str(self.signal_id) if self.signal_id is not None else None,
            "outcome_id": str(self.outcome_id) if self.outcome_id is not None else None,
            "stance": self.stance,
            "quote_text": self.quote_text,
            "quote_start": self.quote_start,
            "quote_end": self.quote_end,
            "snapshot_ref": self.snapshot_ref,
            "snapshot_hash": self.snapshot_hash,
            "created_at": self.created_at.isoformat(),
        }


@dataclass(frozen=True)
class SynthesisConfidenceChange:
    id: UUID
    hypothesis_id: UUID
    from_confidence: str
    to_confidence: str
    cause_kind: str
    evidence_link_id: UUID | None
    transition_ordinal: int | None
    created_at: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "hypothesis_id": str(self.hypothesis_id),
            "from_confidence": self.from_confidence,
            "to_confidence": self.to_confidence,
            "cause_kind": self.cause_kind,
            "evidence_link_id": (
                str(self.evidence_link_id)
                if self.evidence_link_id is not None
                else None
            ),
            "transition_ordinal": self.transition_ordinal,
            "created_at": self.created_at.isoformat(),
        }


@dataclass(frozen=True)
class RetrievedSignalExcerpt:
    signal_id: UUID
    origin_url: str
    source_type: str
    fetched_at: datetime
    snapshot_ref: str
    content_hash: str
    authorization_source: AuthorizationSource
    linked_evidence_link_ids: tuple[UUID, ...]
    linked_hypothesis_ids: tuple[UUID, ...]
    retrieval_score: float
    matched_chunk_indices: tuple[int, ...]
    excerpt_text: str
    excerpt_start: int
    excerpt_end: int
    full_text_chars: int
    truncated: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "signal_id": str(self.signal_id),
            "origin_url": self.origin_url,
            "source_type": self.source_type,
            "fetched_at": self.fetched_at.isoformat(),
            "snapshot_ref": self.snapshot_ref,
            "content_hash": self.content_hash,
            "authorization_source": self.authorization_source,
            "linked_evidence_link_ids": [
                str(value) for value in self.linked_evidence_link_ids
            ],
            "linked_hypothesis_ids": [
                str(value) for value in self.linked_hypothesis_ids
            ],
            "retrieval_score": self.retrieval_score,
            "matched_chunk_indices": list(self.matched_chunk_indices),
            "excerpt_text": self.excerpt_text,
            "excerpt_start": self.excerpt_start,
            "excerpt_end": self.excerpt_end,
            "full_text_chars": self.full_text_chars,
            "truncated": self.truncated,
        }


@dataclass(frozen=True)
class OmittedSignalRecord:
    signal_id: UUID
    authorization_source: AuthorizationSource
    reason: OmissionReason
    retrieval_score: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "signal_id": str(self.signal_id),
            "authorization_source": self.authorization_source,
            "reason": self.reason,
            "retrieval_score": self.retrieval_score,
        }


@dataclass(frozen=True)
class AuthorizedSignalCatalogEntry:
    signal_id: UUID
    origin_url: str
    source_type: str
    fetched_at: datetime
    content_hash: str
    authorization_source: AuthorizationSource
    full_text_chars: int
    snapshot_header: str
    retrieved: bool
    omission_reason: OmissionReason | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "signal_id": str(self.signal_id),
            "origin_url": self.origin_url,
            "source_type": self.source_type,
            "fetched_at": self.fetched_at.isoformat(),
            "content_hash": self.content_hash,
            "authorization_source": self.authorization_source,
            "full_text_chars": self.full_text_chars,
            "snapshot_header": self.snapshot_header,
            "retrieved": self.retrieved,
            "omission_reason": self.omission_reason,
        }


@dataclass(frozen=True)
class SynthesisRetrievalManifest:
    authorized_signal_ids: tuple[UUID, ...]
    retrieved_signal_ids: tuple[UUID, ...]
    omitted_signals: tuple[OmittedSignalRecord, ...]
    total_excerpt_chars: int
    max_signals: int
    max_total_excerpt_chars: int
    max_chars_per_signal: int
    embedding_space_key: str
    manifest_sha256: str
    focus_signal_ids: tuple[UUID, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "authorized_signal_ids": [
                str(value) for value in self.authorized_signal_ids
            ],
            "retrieved_signal_ids": [str(value) for value in self.retrieved_signal_ids],
            "omitted_signals": [value.to_dict() for value in self.omitted_signals],
            "total_excerpt_chars": self.total_excerpt_chars,
            "max_signals": self.max_signals,
            "max_total_excerpt_chars": self.max_total_excerpt_chars,
            "max_chars_per_signal": self.max_chars_per_signal,
            "embedding_space_key": self.embedding_space_key,
            "manifest_sha256": self.manifest_sha256,
            "focus_signal_ids": [str(value) for value in self.focus_signal_ids],
        }


@dataclass(frozen=True, kw_only=True)
class GroundedSynthesisPacket:
    schema_version: str = "watch-grounded-synthesis-v1"
    team_id: UUID
    thread_id: UUID
    thread_title: str
    thread_status: str
    team_world_memory_revision: int
    query: str
    hypotheses: tuple[SynthesisHypothesis, ...]
    evidence_links: tuple[SynthesisEvidenceLink, ...]
    confidence_changes: tuple[SynthesisConfidenceChange, ...]
    retrieved_signal_excerpts: tuple[RetrievedSignalExcerpt, ...]
    retrieval_manifest: SynthesisRetrievalManifest
    authorized_signal_catalog: tuple[AuthorizedSignalCatalogEntry, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "team_id": str(self.team_id),
            "thread_id": str(self.thread_id),
            "thread_title": self.thread_title,
            "thread_status": self.thread_status,
            "team_world_memory_revision": self.team_world_memory_revision,
            "query": self.query,
            "hypotheses": [value.to_dict() for value in self.hypotheses],
            "evidence_links": [value.to_dict() for value in self.evidence_links],
            "confidence_changes": [
                value.to_dict() for value in self.confidence_changes
            ],
            "retrieved_signal_excerpts": [
                value.to_dict() for value in self.retrieved_signal_excerpts
            ],
            "authorized_signal_catalog": [
                value.to_dict() for value in self.authorized_signal_catalog
            ],
            "retrieval_manifest": self.retrieval_manifest.to_dict(),
        }


class _KnowledgeRetriever(Protocol):
    def embed_query(self, query: str) -> tuple[list[float], str]:
        ...

    def current_space(self) -> EmbeddingSpace:
        ...

    def retrieve_domain_passages_for_signals(
        self,
        team_id: UUID,
        query: str,
        *,
        signal_ids: Collection[UUID],
        max_chunks: int = 24,
        session: Session | None = None,
        query_embedding: Sequence[float] | None = None,
        query_embedding_space: EmbeddingSpace | None = None,
    ) -> tuple[RetrievedPassage, ...]:
        ...


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _authorization_source(sources: set[str]) -> AuthorizationSource:
    allowed = {"evidence_link", "matched_disposition", "reviewed_update_thread"}
    if not sources or not sources <= allowed:
        raise SynthesisRetrievalError("authorization_source_invalid")
    if sources == {"evidence_link"}:
        return "evidence_link"
    if sources == {"matched_disposition"}:
        return "matched_disposition"
    if sources == {"evidence_link", "matched_disposition"}:
        return "both"
    if sources == {"reviewed_update_thread"}:
        return "reviewed_update_thread"
    return "multiple"


def _strict_snapshot_text(
    snapshot_store: SnapshotStore,
    signal: Signal,
) -> tuple[bytes, str]:
    try:
        raw = snapshot_store.read(signal.snapshot_ref)
    except SnapshotIntegrityError as error:
        raise SynthesisRetrievalError("snapshot_integrity_failure") from error
    if content_hash(raw) != signal.content_hash:
        raise SynthesisRetrievalError("signal_snapshot_hash_mismatch")
    try:
        return raw, raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise SynthesisRetrievalError("signal_snapshot_not_utf8") from error


def _extract_snapshot_header(full_text: str, *, max_chars: int = 240) -> str:
    lines = [line.strip() for line in full_text.splitlines() if line.strip()]
    if not lines:
        return ""
    header = lines[0]
    if len(lines) > 1 and lines[1].lower().startswith("title:"):
        header = f"{header} | {lines[1]}"
    return " ".join(header.split())[:max_chars]


def _header_matched_signal_ids(
    query: str,
    indexed_ids: Sequence[UUID],
    verified_signal_text: dict[UUID, str],
    *,
    max_range_span: int,
) -> list[UUID]:
    """Match exact document IDs in verified snapshot headers within the indexed allow-list."""
    signals_by_header_id: dict[str, list[UUID]] = {}
    for signal_id in indexed_ids:
        header = _extract_snapshot_header(verified_signal_text[signal_id])
        match = _HEADER_ID_RE.match(header)
        if match is not None:
            signals_by_header_id.setdefault(match.group(1), []).append(signal_id)

    if not signals_by_header_id:
        return []

    matched_ids: set[UUID] = set()
    for match in _QUERY_ID_REF_RE.finditer(query):
        prefix, start_str, end_prefix, end_str = match.groups()
        if end_str is None:
            matched_ids.update(signals_by_header_id.get(prefix + start_str, ()))
            continue
        if end_prefix is not None and end_prefix != prefix:
            continue
        start_num = int(start_str)
        end_num = int(end_str)
        span = end_num - start_num + 1
        if start_num > end_num or span > max_range_span:
            continue
        width = (
            len(start_str)
            if len(start_str) > 1 and start_str.startswith("0")
            else 0
        )
        for number in range(start_num, end_num + 1):
            number_text = f"{number:0{width}d}" if width else str(number)
            matched_ids.update(signals_by_header_id.get(prefix + number_text, ()))

    return sorted(matched_ids, key=str)


def _plain_text_raw_index_map(full_text: str) -> list[int]:
    """Map normalized plain-text character positions back to raw UTF-8 text."""
    raw_index_map: list[int] = []
    pending_whitespace_index: int | None = None
    has_content = False
    start_index = 1 if full_text.startswith("\ufeff") else 0

    for raw_index in range(start_index, len(full_text)):
        character = full_text[raw_index]
        if re.fullmatch(r"\s", character) is not None:
            if has_content and pending_whitespace_index is None:
                pending_whitespace_index = raw_index
            continue
        if pending_whitespace_index is not None:
            raw_index_map.append(pending_whitespace_index)
            pending_whitespace_index = None
        raw_index_map.append(raw_index)
        has_content = True

    return raw_index_map


def _excerpt_window(
    raw_bytes: bytes,
    full_text: str,
    chunk_text: str,
    chunk_index: int,
    maximum_chars: int,
) -> tuple[str, int, int, bool]:
    try:
        normalized = normalize_source_text(raw_bytes)
        decoded_without_bom = raw_bytes.decode("utf-8-sig")
    except (KnowledgeIndexError, UnicodeDecodeError) as error:
        raise SynthesisRetrievalError("snapshot_normalization_failed") from error

    chunk_start = chunk_index * CHUNK_STEP_CHARACTERS
    chunk_end = chunk_start + len(chunk_text)
    if chunk_index < 0 or normalized[chunk_start:chunk_end] != chunk_text:
        raise SynthesisRetrievalError("matched_chunk_not_exact_snapshot_span")

    if len(full_text) <= maximum_chars:
        return full_text, 0, len(full_text), False

    norm_center = (chunk_start + chunk_end) // 2
    if re.search(r"<[A-Za-z!/][^>]{0,256}>", decoded_without_bom):
        center = round(
            (norm_center / max(1, len(normalized))) * len(full_text)
        )
    else:
        raw_index_map = _plain_text_raw_index_map(full_text)
        if len(raw_index_map) != len(normalized):
            raise SynthesisRetrievalError("snapshot_normalization_offset_map_invalid")
        center = raw_index_map[min(norm_center, len(raw_index_map) - 1)]
    center = max(0, min(center, len(full_text)))

    window_length = min(maximum_chars, len(full_text))
    excerpt_start = max(0, center - window_length // 2)
    excerpt_end = excerpt_start + window_length
    if excerpt_end > len(full_text):
        excerpt_end = len(full_text)
        excerpt_start = excerpt_end - window_length
    excerpt_text = full_text[excerpt_start:excerpt_end]
    if full_text[excerpt_start:excerpt_end] != excerpt_text:
        raise SynthesisRetrievalError("excerpt_window_integrity_failure")
    return excerpt_text, excerpt_start, excerpt_end, True


class GroundedSynthesisRetriever:
    """Assemble one bounded, canonical Thread + Signal synthesis packet."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        snapshot_store: SnapshotStore,
        knowledge_retriever: _KnowledgeRetriever,
    ) -> None:
        self._session_factory = session_factory
        self._snapshot_store = snapshot_store
        self._knowledge_retriever = knowledge_retriever

    def retrieve(
        self,
        *,
        team_id: UUID,
        thread_id: UUID,
        query: str,
        budget: SynthesisRetrievalBudget | None = None,
        focus_signal_ids: Collection[UUID] | None = None,
    ) -> GroundedSynthesisPacket:
        if not isinstance(query, str) or not query.strip():
            raise SynthesisRetrievalError("query_invalid")
        active_budget = budget if budget is not None else SynthesisRetrievalBudget()
        if focus_signal_ids is None:
            active_focus_ids: tuple[UUID, ...] = ()
        else:
            if isinstance(focus_signal_ids, (str, bytes)) or not isinstance(
                focus_signal_ids, Collection
            ):
                raise SynthesisRetrievalError("focus_signal_ids_invalid")
            focus_values: list[UUID] = []
            seen_focus_ids: set[UUID] = set()
            for value in focus_signal_ids:
                if not isinstance(value, UUID):
                    raise SynthesisRetrievalError("focus_signal_ids_invalid")
                if value not in seen_focus_ids:
                    seen_focus_ids.add(value)
                    focus_values.append(value)
            active_focus_ids = tuple(focus_values)
        if len(active_focus_ids) > active_budget.max_signals:
            raise SynthesisRetrievalError("focus_signal_ids_exceed_max_signals")
        normalized_query = query.strip()

        # The provider call must finish before the PostgreSQL transaction opens.
        try:
            query_vector, embedding_space_key = self._knowledge_retriever.embed_query(
                normalized_query
            )
            query_space = self._knowledge_retriever.current_space()
        except Exception as error:
            raise SynthesisRetrievalError("query_embedding_failed") from error
        if (
            not isinstance(embedding_space_key, str)
            or not embedding_space_key
            or query_space.key != embedding_space_key
        ):
            raise SynthesisRetrievalError("query_embedding_space_invalid")

        with self._session_factory() as session:
            with session.begin():
                session.connection(
                    execution_options={"isolation_level": "REPEATABLE READ"}
                )
                session.execute(text("SET TRANSACTION READ ONLY"))

                team = session.scalar(select(Team).where(Team.id == team_id))
                if team is None:
                    raise SynthesisRetrievalError("team_not_found")
                if team.status != "active" or not team.domain.strip():
                    raise SynthesisRetrievalError("team_not_active")
                policy = session.scalar(
                    select(TeamPolicy)
                    .where(TeamPolicy.team_id == team_id)
                    .order_by(TeamPolicy.version.desc())
                    .limit(1)
                )
                if policy is None:
                    raise SynthesisRetrievalError("team_policy_missing")
                thread = session.scalar(
                    select(Thread).where(Thread.id == thread_id)
                )
                if thread is None:
                    raise SynthesisRetrievalError("thread_not_found")
                if thread.team_id != team_id or thread.domain != team.domain:
                    raise SynthesisRetrievalError("thread_team_domain_mismatch")

                revision = team.world_memory_revision
                if type(revision) is not int or revision < 0:
                    raise SynthesisRetrievalError("team_world_memory_revision_invalid")

                hypotheses_rows = list(
                    session.scalars(
                        select(Hypothesis)
                        .where(
                            Hypothesis.team_id == team_id,
                            Hypothesis.thread_id == thread_id,
                        )
                        .order_by(Hypothesis.created_at, Hypothesis.id)
                    )
                )
                hypothesis_ids = tuple(row.id for row in hypotheses_rows)
                if hypothesis_ids:
                    all_evidence_rows = list(
                        session.scalars(
                            select(EvidenceLink)
                            .where(
                                EvidenceLink.team_id == team_id,
                                EvidenceLink.subject_kind == "hypothesis",
                                EvidenceLink.hypothesis_id.in_(hypothesis_ids),
                            )
                            .order_by(EvidenceLink.created_at, EvidenceLink.id)
                        )
                    )
                    confidence_rows = list(
                        session.scalars(
                            select(ConfidenceChange)
                            .where(
                                ConfidenceChange.team_id == team_id,
                                ConfidenceChange.hypothesis_id.in_(hypothesis_ids),
                            )
                            .order_by(
                                ConfidenceChange.created_at.asc(),
                                ConfidenceChange.transition_ordinal.asc().nulls_first(),
                                ConfidenceChange.id.asc(),
                            )
                        )
                    )
                    evidence_rows = _select_bounded_evidence_links(
                        all_evidence_rows,
                        confidence_rows,
                        active_budget.max_evidence_links,
                    )
                    all_evidence_signal_links: list[tuple[UUID, UUID, UUID]] = []
                    for row in all_evidence_rows:
                        if row.signal_id is None:
                            continue
                        if row.hypothesis_id is None:
                            raise SynthesisRetrievalError(
                                "evidence_signal_authorization_invalid"
                            )
                        all_evidence_signal_links.append(
                            (row.id, row.hypothesis_id, row.signal_id)
                        )
                    all_linked_signal_ids = {
                        linked_signal_id
                        for _, _, linked_signal_id in all_evidence_signal_links
                    }
                else:
                    evidence_rows = []
                    confidence_rows = []
                    all_evidence_signal_links = []
                    all_linked_signal_ids = set()

                authorization: dict[UUID, set[str]] = {
                    signal_id: {"evidence_link"}
                    for signal_id in all_linked_signal_ids
                    if signal_id is not None
                }
                if active_budget.include_matched_dispositions:
                    matched_ids = session.scalars(
                        select(SignalDisposition.signal_id).where(
                            SignalDisposition.team_id == team_id,
                            SignalDisposition.disposition == "matched",
                            # The canonical ORM column is named thread_id.
                            SignalDisposition.thread_id == thread_id,
                        )
                    )
                    for signal_id in matched_ids:
                        authorization.setdefault(signal_id, set()).add(
                            "matched_disposition"
                        )

                if active_budget.include_reviewed_update_threads:
                    reviewed_payloads: list[Any] = list(session.scalars(
                        select(Event.payload)
                        .join(Task, Event.task_id == Task.id)
                        .where(
                            Task.team_id == team_id,
                            Task.task_type == "update_thread",
                            Task.status == "done",
                            Event.task_id == Task.id,
                            Event.type == "update_thread_requested",
                        )
                    ))
                    for payload in reviewed_payloads:
                        if (
                            not isinstance(payload, dict)
                            or payload.get("team_id") != str(team_id)
                            or payload.get("thread_id") != str(thread_id)
                        ):
                            continue
                        raw_signal_id = payload.get("signal_id")
                        if raw_signal_id is None:
                            continue
                        try:
                            reviewed_signal_id = UUID(raw_signal_id)
                        except (TypeError, ValueError, AttributeError):
                            raise SynthesisRetrievalError(
                                "reviewed_signal_authorization_invalid"
                            ) from None
                        if (
                            not isinstance(raw_signal_id, str)
                            or str(reviewed_signal_id) != raw_signal_id
                        ):
                            raise SynthesisRetrievalError(
                                "reviewed_signal_authorization_invalid"
                            )
                        authorization.setdefault(reviewed_signal_id, set()).add(
                            "reviewed_update_thread"
                        )

                authorized_signal_ids = tuple(sorted(authorization, key=str))
                unauthorized_focus = [
                    signal_id
                    for signal_id in active_focus_ids
                    if signal_id not in authorization
                ]
                if unauthorized_focus:
                    raise SynthesisRetrievalError("focus_signal_unauthorized")
                signal_rows: dict[UUID, Signal] = {}
                if authorized_signal_ids:
                    signal_rows = {
                        row.id: row
                        for row in session.scalars(
                            select(Signal).where(
                                Signal.id.in_(authorized_signal_ids)
                            )
                        )
                    }
                    if set(signal_rows) != set(authorized_signal_ids):
                        raise SynthesisRetrievalError("authorized_signal_missing")
                    if any(
                        "reviewed_update_thread" in authorization[signal_id]
                        and signal_rows[signal_id].domain != team.domain
                        for signal_id in authorized_signal_ids
                    ):
                        raise SynthesisRetrievalError("reviewed_signal_domain_mismatch")

                # Verify every bounded EvidenceLink against its canonical source.
                verified_signal_text: dict[UUID, str] = {}
                verified_raw_bytes: dict[UUID, bytes] = {}
                evidence_links: list[SynthesisEvidenceLink] = []
                for link in evidence_rows:
                    if link.hypothesis_id is None:
                        raise SynthesisRetrievalError("evidence_hypothesis_missing")
                    if link.source_kind == "signal":
                        if link.signal_id is None or link.outcome_id is not None:
                            raise SynthesisRetrievalError(
                                "evidence_signal_reference_invalid"
                            )
                        signal = session.get(Signal, link.signal_id)
                        if signal is None or signal.domain != team.domain:
                            raise SynthesisRetrievalError(
                                "evidence_signal_domain_mismatch"
                            )
                        if (
                            link.snapshot_ref is not None
                            and link.snapshot_ref != signal.snapshot_ref
                        ) or (
                            link.snapshot_hash is not None
                            and link.snapshot_hash != signal.content_hash
                        ):
                            raise SynthesisRetrievalError(
                                "evidence_snapshot_pin_mismatch"
                            )
                        if signal.id not in verified_signal_text:
                            raw_bytes, full_text = _strict_snapshot_text(
                                self._snapshot_store, signal
                            )
                            verified_raw_bytes[signal.id] = raw_bytes
                            verified_signal_text[signal.id] = full_text
                        full_text = verified_signal_text[signal.id]
                        quote = link.quote_text
                        if (
                            quote is None
                            and (
                                link.quote_start is not None
                                or link.quote_end is not None
                            )
                        ) or (
                            quote is not None
                            and (
                                link.quote_start is None
                                or link.quote_end is None
                                or not quote
                                or link.quote_start < 0
                                or link.quote_end <= link.quote_start
                                or link.quote_end > len(full_text)
                                or full_text[link.quote_start : link.quote_end] != quote
                            )
                        ):
                            raise SynthesisRetrievalError("evidence_quote_mismatch")
                    elif link.source_kind == "outcome":
                        if link.outcome_id is None or link.signal_id is not None:
                            raise SynthesisRetrievalError(
                                "evidence_outcome_reference_invalid"
                            )
                        outcome = session.get(Outcome, link.outcome_id)
                        if outcome is None or outcome.team_id != team_id:
                            raise SynthesisRetrievalError(
                                "evidence_outcome_team_mismatch"
                            )
                    else:
                        raise SynthesisRetrievalError("evidence_source_kind_invalid")

                    evidence_links.append(
                        SynthesisEvidenceLink(
                            id=link.id,
                            hypothesis_id=link.hypothesis_id,
                            source_kind=link.source_kind,
                            signal_id=link.signal_id,
                            outcome_id=link.outcome_id,
                            stance=link.stance,
                            quote_text=link.quote_text,
                            quote_start=link.quote_start,
                            quote_end=link.quote_end,
                            snapshot_ref=link.snapshot_ref,
                            snapshot_hash=link.snapshot_hash,
                            created_at=link.created_at,
                        )
                    )

                hypotheses = tuple(
                    SynthesisHypothesis(
                        id=row.id,
                        statement=row.statement,
                        status=row.status,
                        confidence=row.confidence,
                        created_at=row.created_at,
                    )
                    for row in hypotheses_rows
                )
                confidence_changes = tuple(
                    SynthesisConfidenceChange(
                        id=row.id,
                        hypothesis_id=row.hypothesis_id,
                        from_confidence=row.from_confidence,
                        to_confidence=row.to_confidence,
                        cause_kind=row.cause_kind,
                        evidence_link_id=row.evidence_link_id,
                        transition_ordinal=row.transition_ordinal,
                        created_at=row.created_at,
                    )
                    for row in confidence_rows
                )

                authorization_sources = {
                    signal_id: _authorization_source(sources)
                    for signal_id, sources in authorization.items()
                }
                allowed_sources = HybridKnowledgeRetriever._allowed_sources(
                    policy.rules
                )
                policy_authorized: list[UUID] = []
                omitted_by_id: dict[UUID, OmittedSignalRecord] = {}
                for signal_id in authorized_signal_ids:
                    signal = signal_rows[signal_id]
                    if (
                        signal.domain != team.domain
                        or (signal.origin_url, signal.source_type)
                        not in allowed_sources
                    ):
                        omitted_by_id[signal_id] = OmittedSignalRecord(
                            signal_id=signal_id,
                            authorization_source=authorization_sources[signal_id],
                            reason="policy_unauthorized",
                            retrieval_score=None,
                        )
                    else:
                        policy_authorized.append(signal_id)

                indexed_ids: list[UUID] = []
                if policy_authorized:
                    # Verify exact per-Signal pins after the indexed candidate count.
                    for signal_id in policy_authorized:
                        signal = signal_rows[signal_id]
                        count = session.scalar(
                            select(func.count())
                            .select_from(KnowledgeChunk)
                            .where(
                                KnowledgeChunk.signal_id == signal_id,
                                KnowledgeChunk.chunking_version == CHUNKING_VERSION,
                                KnowledgeChunk.embedding_space_key == query_space.key,
                                KnowledgeChunk.embedding_provider
                                == query_space.provider,
                                KnowledgeChunk.embedding_model == query_space.model,
                                KnowledgeChunk.embedding_revision
                                == query_space.revision,
                                KnowledgeChunk.embedding_configuration
                                == query_space.configuration,
                                KnowledgeChunk.embedding_dimensions
                                == query_space.dimensions,
                                KnowledgeChunk.source_snapshot_ref
                                == signal.snapshot_ref,
                                KnowledgeChunk.source_content_hash
                                == signal.content_hash,
                            )
                        )
                        if count:
                            indexed_ids.append(signal_id)
                        else:
                            omitted_by_id[signal_id] = OmittedSignalRecord(
                                signal_id=signal_id,
                                authorization_source=authorization_sources[signal_id],
                                reason="not_indexed",
                                retrieval_score=None,
                            )

                # Verify every indexed authorized Snapshot before candidate search.
                # Candidate verification may otherwise silently skip a corrupt source.
                for signal_id in indexed_ids:
                    if signal_id not in verified_signal_text:
                        raw_bytes, full_text = _strict_snapshot_text(
                            self._snapshot_store, signal_rows[signal_id]
                        )
                        verified_raw_bytes[signal_id] = raw_bytes
                        verified_signal_text[signal_id] = full_text

                passages: tuple[RetrievedPassage, ...] = ()
                if indexed_ids:
                    max_chunks = min(
                        256,
                        max(
                            24,
                            len(indexed_ids) * active_budget.max_chunks_per_signal,
                        ),
                    )
                    try:
                        knowledge_retriever = self._knowledge_retriever
                        retrieve_for_signals = (
                            knowledge_retriever.retrieve_domain_passages_for_signals
                        )
                        passages = retrieve_for_signals(
                            team_id,
                            normalized_query,
                            signal_ids=indexed_ids,
                            max_chunks=max_chunks,
                            session=session,
                            query_embedding=query_vector,
                            query_embedding_space=query_space,
                        )
                    except (KnowledgeIndexError, ValueError, RuntimeError) as error:
                        raise SynthesisRetrievalError(
                            "domain_passage_retrieval_failed"
                        ) from error
                    if any(
                        passage.embedding_space_key != embedding_space_key
                        for passage in passages
                    ):
                        raise SynthesisRetrievalError(
                            "embedding_space_changed_during_retrieval"
                        )

                passages_by_signal: dict[UUID, list[RetrievedPassage]] = {}
                for passage in passages:
                    if (
                        passage.signal_id is None
                        or passage.signal_id not in indexed_ids
                    ):
                        raise SynthesisRetrievalError(
                            "retriever_returned_unrequested_signal"
                        )
                    passages_by_signal.setdefault(passage.signal_id, []).append(passage)

                focus_set = set(active_focus_ids)
                header_matched_ids = [
                    signal_id
                    for signal_id in _header_matched_signal_ids(
                        normalized_query,
                        indexed_ids,
                        verified_signal_text,
                        max_range_span=active_budget.max_signals,
                    )
                    if signal_id not in focus_set
                ]
                header_matched_set = set(header_matched_ids)
                missing_priority_ids = list(
                    dict.fromkeys(
                        signal_id
                        for signal_id in (*active_focus_ids, *header_matched_ids)
                        if signal_id in indexed_ids
                        and signal_id not in passages_by_signal
                    )
                )
                if missing_priority_ids:
                    try:
                        retriever = self._knowledge_retriever
                        retrieve = retriever.retrieve_domain_passages_for_signals
                        focused_passages = retrieve(
                            team_id,
                            normalized_query,
                            signal_ids=missing_priority_ids,
                            max_chunks=max(len(missing_priority_ids), 8),
                            session=session,
                            query_embedding=query_vector,
                            query_embedding_space=query_space,
                        )
                    except (KnowledgeIndexError, ValueError, RuntimeError) as error:
                        raise SynthesisRetrievalError(
                            "domain_passage_retrieval_failed"
                        ) from error
                    missing_priority_set = set(missing_priority_ids)
                    for passage in focused_passages:
                        if passage.embedding_space_key != embedding_space_key:
                            raise SynthesisRetrievalError(
                                "embedding_space_changed_during_retrieval"
                            )
                        if passage.signal_id not in missing_priority_set:
                            raise SynthesisRetrievalError(
                                "retriever_returned_unrequested_signal"
                            )
                        passages_by_signal.setdefault(passage.signal_id, []).append(
                            passage
                        )

                ranked_by_id: dict[
                    UUID, tuple[float, UUID, RetrievedPassage | None]
                ] = {}
                for signal_id, signal_passages in passages_by_signal.items():
                    top_passage = min(
                        signal_passages,
                        key=lambda value: (
                            -value.score,
                            value.chunk_index,
                            str(value.chunk_id),
                        ),
                    )
                    if not math.isfinite(top_passage.score):
                        raise SynthesisRetrievalError("retrieval_score_invalid")
                    ranked_by_id[signal_id] = (
                        top_passage.score,
                        signal_id,
                        top_passage,
                    )
                focused_ranked = [
                    ranked_by_id.get(signal_id, (0.0, signal_id, None))
                    for signal_id in active_focus_ids
                    if signal_id in indexed_ids
                ]
                header_ranked = sorted(
                    (
                        value
                        for signal_id, value in ranked_by_id.items()
                        if signal_id in header_matched_set
                    ),
                    key=lambda item: (-item[0], str(item[1])),
                )
                remaining_ranked = sorted(
                    (
                        value
                        for signal_id, value in ranked_by_id.items()
                        if signal_id not in focus_set
                        and signal_id not in header_matched_set
                    ),
                    key=lambda item: (-item[0], str(item[1])),
                )
                ranked_signals = focused_ranked + header_ranked + remaining_ranked
                ranked_signal_ids = {value[1] for value in ranked_signals}

                links_by_signal: dict[UUID, set[UUID]] = {}
                hypotheses_by_signal: dict[UUID, set[UUID]] = {}
                for evidence_id, hypothesis_id, signal_id in all_evidence_signal_links:
                    links_by_signal.setdefault(signal_id, set()).add(evidence_id)
                    hypotheses_by_signal.setdefault(signal_id, set()).add(
                        hypothesis_id
                    )

                retrieved_excerpts: list[RetrievedSignalExcerpt] = []
                total_excerpt_chars = 0
                for retrieval_score, signal_id, ranked_passage in ranked_signals:
                    signal = signal_rows[signal_id]
                    if len(retrieved_excerpts) >= active_budget.max_signals:
                        omitted_by_id[signal_id] = OmittedSignalRecord(
                            signal_id=signal_id,
                            authorization_source=authorization_sources[signal_id],
                            reason="rank_cutoff",
                            retrieval_score=retrieval_score,
                        )
                        continue
                    remaining = (
                        active_budget.max_total_excerpt_chars - total_excerpt_chars
                    )
                    if remaining < active_budget.min_excerpt_chars:
                        omitted_by_id[signal_id] = OmittedSignalRecord(
                            signal_id=signal_id,
                            authorization_source=authorization_sources[signal_id],
                            reason="char_budget_exceeded",
                            retrieval_score=retrieval_score,
                        )
                        continue
                    signal_full_text = verified_signal_text[signal_id]
                    raw_bytes = verified_raw_bytes[signal_id]
                    excerpt_limit = min(
                        active_budget.max_chars_per_signal,
                        remaining,
                    )
                    if ranked_passage is None:
                        excerpt = signal_full_text[:excerpt_limit]
                        excerpt_start = 0
                        excerpt_end = len(excerpt)
                        truncated = len(signal_full_text) > excerpt_limit
                    else:
                        excerpt, excerpt_start, excerpt_end, truncated = (
                            _excerpt_window
                        )(
                            raw_bytes,
                            signal_full_text,
                            ranked_passage.text,
                            ranked_passage.chunk_index,
                            excerpt_limit,
                        )
                    if (
                        signal_full_text[excerpt_start:excerpt_end] != excerpt
                    ):
                        raise SynthesisRetrievalError(
                            "excerpt_window_integrity_failure"
                        )

                    matched_chunks = sorted(
                        {
                            passage.chunk_index
                            for passage in sorted(
                                passages_by_signal.get(signal_id, []),
                                key=lambda value: (
                                    -value.score,
                                    value.chunk_index,
                                    str(value.chunk_id),
                                ),
                            )[: active_budget.max_chunks_per_signal]
                        }
                    )
                    retrieved_excerpts.append(
                        RetrievedSignalExcerpt(
                            signal_id=signal_id,
                            origin_url=signal.origin_url,
                            source_type=signal.source_type,
                            fetched_at=signal.fetched_at,
                            snapshot_ref=signal.snapshot_ref,
                            content_hash=signal.content_hash,
                            authorization_source=authorization_sources[signal_id],
                            linked_evidence_link_ids=tuple(
                                sorted(links_by_signal.get(signal_id, set()), key=str)
                            ),
                            linked_hypothesis_ids=tuple(
                                sorted(
                                    hypotheses_by_signal.get(signal_id, set()),
                                    key=str,
                                )
                            ),
                            retrieval_score=retrieval_score,
                            matched_chunk_indices=tuple(matched_chunks),
                            excerpt_text=excerpt,
                            excerpt_start=excerpt_start,
                            excerpt_end=excerpt_end,
                            full_text_chars=len(signal_full_text),
                            truncated=truncated,
                        )
                    )
                    total_excerpt_chars += len(excerpt)

                # Indexed authorized Signals outside the hybrid candidate union are
                # still accounted for, but have no defensible retrieval score.
                for signal_id in indexed_ids:
                    if (
                        signal_id not in ranked_signal_ids
                        and signal_id not in omitted_by_id
                    ):
                        omitted_by_id[signal_id] = OmittedSignalRecord(
                            signal_id=signal_id,
                            authorization_source=authorization_sources[signal_id],
                            reason="rank_cutoff",
                            retrieval_score=None,
                        )

                retrieved_signal_ids = tuple(
                    value.signal_id for value in retrieved_excerpts
                )
                omitted_signals = tuple(
                    omitted_by_id[value]
                    for value in sorted(omitted_by_id, key=str)
                )
                retrieved_set = set(retrieved_signal_ids)
                omitted_set = {value.signal_id for value in omitted_signals}
                if (
                    retrieved_set & omitted_set
                    or retrieved_set | omitted_set != set(authorized_signal_ids)
                ):
                    raise SynthesisRetrievalError("authorized_signal_partition_invalid")

                indexed_signal_ids = set(indexed_ids)
                catalog_entries: list[AuthorizedSignalCatalogEntry] = []
                for signal_id in authorized_signal_ids:
                    signal = signal_rows[signal_id]
                    catalog_text = (
                        verified_signal_text[signal_id]
                        if signal_id in indexed_signal_ids
                        and signal_id in verified_signal_text
                        else None
                    )
                    catalog_entries.append(
                        AuthorizedSignalCatalogEntry(
                            signal_id=signal_id,
                            origin_url=signal.origin_url,
                            source_type=signal.source_type,
                            fetched_at=signal.fetched_at,
                            content_hash=signal.content_hash,
                            authorization_source=authorization_sources[signal_id],
                            full_text_chars=(
                                len(catalog_text) if catalog_text is not None else 0
                            ),
                            snapshot_header=(
                                _extract_snapshot_header(catalog_text)
                                if catalog_text is not None
                                else ""
                            ),
                            retrieved=signal_id in retrieved_set,
                            omission_reason=(
                                None
                                if signal_id in retrieved_set
                                else omitted_by_id[signal_id].reason
                            ),
                        )
                    )
                authorized_signal_catalog = tuple(catalog_entries)

                manifest_basis: dict[str, Any] = {
                    "authorized_signal_ids": [
                        str(value) for value in authorized_signal_ids
                    ],
                    "retrieved_signal_ids": [
                        str(value) for value in retrieved_signal_ids
                    ],
                    "omitted_signals": [
                        value.to_dict() for value in omitted_signals
                    ],
                    "total_excerpt_chars": total_excerpt_chars,
                    "max_signals": active_budget.max_signals,
                    "max_total_excerpt_chars": active_budget.max_total_excerpt_chars,
                    "max_chars_per_signal": active_budget.max_chars_per_signal,
                    "embedding_space_key": embedding_space_key,
                    "team_id": str(team_id),
                    "thread_id": str(thread_id),
                    "team_world_memory_revision": revision,
                    "query": normalized_query,
                    "excerpt_pins": [
                        {
                            "signal_id": str(value.signal_id),
                            "content_hash": value.content_hash,
                            "excerpt_start": value.excerpt_start,
                            "excerpt_end": value.excerpt_end,
                        }
                        for value in retrieved_excerpts
                    ],
                }
                if active_focus_ids:
                    manifest_basis["focus_signal_ids"] = [
                        str(value) for value in active_focus_ids
                    ]
                manifest_sha256 = "sha256:" + hashlib.sha256(
                    _canonical_json(manifest_basis).encode("utf-8")
                ).hexdigest()
                manifest = SynthesisRetrievalManifest(
                    authorized_signal_ids=authorized_signal_ids,
                    retrieved_signal_ids=retrieved_signal_ids,
                    omitted_signals=omitted_signals,
                    total_excerpt_chars=total_excerpt_chars,
                    max_signals=active_budget.max_signals,
                    max_total_excerpt_chars=active_budget.max_total_excerpt_chars,
                    max_chars_per_signal=active_budget.max_chars_per_signal,
                    embedding_space_key=embedding_space_key,
                    manifest_sha256=manifest_sha256,
                    focus_signal_ids=active_focus_ids,
                )
                return GroundedSynthesisPacket(
                    team_id=team_id,
                    thread_id=thread_id,
                    thread_title=thread.title,
                    thread_status=thread.status,
                    team_world_memory_revision=revision,
                    query=normalized_query,
                    hypotheses=hypotheses,
                    evidence_links=tuple(evidence_links),
                    confidence_changes=confidence_changes,
                    retrieved_signal_excerpts=tuple(retrieved_excerpts),
                    retrieval_manifest=manifest,
                    authorized_signal_catalog=authorized_signal_catalog,
                )


@dataclass(frozen=True)
class RetrievalAuditResult:
    expected_relevant_signal_ids: tuple[UUID, ...]
    retrieved_relevant_ids: tuple[UUID, ...]
    missed_not_authorized_ids: tuple[UUID, ...]
    missed_omitted_by_retriever: tuple[tuple[UUID, OmissionReason], ...]
    retrieved_irrelevant_ids: tuple[UUID, ...]
    retrieval_recall: float | None
    retrieval_precision: float | None
    authorized_coverage: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "expected_relevant_signal_ids": [
                str(value) for value in self.expected_relevant_signal_ids
            ],
            "retrieved_relevant_ids": [
                str(value) for value in self.retrieved_relevant_ids
            ],
            "missed_not_authorized_ids": [
                str(value) for value in self.missed_not_authorized_ids
            ],
            "missed_omitted_by_retriever": [
                {"signal_id": str(signal_id), "reason": reason}
                for signal_id, reason in self.missed_omitted_by_retriever
            ],
            "retrieved_irrelevant_ids": [
                str(value) for value in self.retrieved_irrelevant_ids
            ],
            "retrieval_recall": self.retrieval_recall,
            "retrieval_precision": self.retrieval_precision,
            "authorized_coverage": self.authorized_coverage,
        }


def evaluate_retrieval_audit(
    manifest: SynthesisRetrievalManifest,
    expected_relevant_signal_ids: Collection[UUID],
) -> RetrievalAuditResult:
    """Separate Signals missing authorization from authorized retrieval misses."""
    expected = set(expected_relevant_signal_ids)
    retrieved = set(manifest.retrieved_signal_ids)
    authorized = set(manifest.authorized_signal_ids)
    omitted_reasons = {
        value.signal_id: value.reason for value in manifest.omitted_signals
    }

    relevant_retrieved = tuple(sorted(expected & retrieved, key=str))
    missed_not_authorized = tuple(sorted(expected - authorized, key=str))
    missed_omitted = tuple(
        (signal_id, omitted_reasons[signal_id])
        for signal_id in sorted(expected & set(omitted_reasons), key=str)
    )
    retrieved_irrelevant = tuple(sorted(retrieved - expected, key=str))
    recall = len(relevant_retrieved) / len(expected) if expected else None
    precision = (
        len(relevant_retrieved) / len(retrieved) if retrieved else None
    )
    authorized_coverage = (
        len(expected & authorized) / len(expected) if expected else None
    )
    return RetrievalAuditResult(
        expected_relevant_signal_ids=tuple(sorted(expected, key=str)),
        retrieved_relevant_ids=relevant_retrieved,
        missed_not_authorized_ids=missed_not_authorized,
        missed_omitted_by_retriever=missed_omitted,
        retrieved_irrelevant_ids=retrieved_irrelevant,
        retrieval_recall=recall,
        retrieval_precision=precision,
        authorized_coverage=authorized_coverage,
    )
