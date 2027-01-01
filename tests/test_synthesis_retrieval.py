"""PostgreSQL proofs for bounded, canonical grounded-synthesis retrieval."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Sequence
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from core.embeddings import EmbeddingBatch, EmbeddingSpace
from core.knowledge_index import (
    CHUNK_STEP_CHARACTERS,
    CHUNKING_VERSION,
    HybridKnowledgeRetriever,
    chunk_source_text,
    normalize_source_text,
    text_hash,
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
from core.snapshot_store import SnapshotStore
from core.synthesis_retrieval import (
    GroundedSynthesisPacket,
    GroundedSynthesisRetriever,
    OmittedSignalRecord,
    RetrievalAuditResult,
    SynthesisRetrievalBudget,
    SynthesisRetrievalError,
    SynthesisRetrievalManifest,
    _header_matched_signal_ids,
    evaluate_retrieval_audit,
)

pytestmark = pytest.mark.isolated_db

_DOMAIN = "synthesis-test-domain"
_QUERY = "queryanchor"


class _EmbeddingProvider:
    def __init__(self) -> None:
        self.space = EmbeddingSpace(
            provider="grounded-synthesis-test",
            model="deterministic-four-dimensional",
            revision="r1",
            dimensions=4,
            configuration="grounded-synthesis-test-v1",
        )
        self.calls: list[tuple[str, ...]] = []

    def current_space(self) -> EmbeddingSpace:
        return self.space

    def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        self.calls.append(tuple(texts))
        return EmbeddingBatch(
            space=self.space,
            vectors=tuple((1.0, 0.0, 0.0, 0.0) for _ in texts),
        )


class _HeaderRankingEmbeddingProvider(_EmbeddingProvider):
    def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        self.calls.append(tuple(texts))
        return EmbeddingBatch(
            space=self.space,
            vectors=tuple(
                (1.0, 0.0, 0.0, 0.0)
                if "denseanchor" in value.casefold()
                else (0.0, 1.0, 0.0, 0.0)
                for value in texts
            ),
        )


@dataclass(frozen=True)
class _Graph:
    team_id: UUID
    policy_id: UUID
    task_id: UUID
    thread_id: UUID
    hypothesis_id: UUID
    domain: str = _DOMAIN


def _add_graph(
    session: Session,
    *,
    allowed_sources: Sequence[tuple[str, str]],
    domain: str = _DOMAIN,
) -> _Graph:
    team_id, policy_id, task_id, thread_id, hypothesis_id = (
        uuid4() for _ in range(5)
    )
    now = datetime.now(timezone.utc)
    session.add(Team(id=team_id, domain=domain, status="active"))
    session.flush()
    session.add(
        TeamPolicy(
            id=policy_id,
            team_id=team_id,
            version=1,
            rules={
                "sources": [
                    {"origin_url": origin_url, "source_type": source_type}
                    for origin_url, source_type in allowed_sources
                ]
            },
        )
    )
    session.flush()
    session.add(
        Task(
            id=task_id,
            team_id=team_id,
            task_type="ingest_source",
            status="running",
            attempt_count=1,
            policy_version=1,
            allowed_writes=["Signal"],
            budget={"max_tool_calls": 0, "max_cost_usd": 0.0},
        )
    )
    session.flush()
    session.add(
        Thread(
            id=thread_id,
            team_id=team_id,
            domain=domain,
            title="Grounded synthesis test thread",
            status="active",
            created_at=now,
            last_updated_at=now,
        )
    )
    session.flush()
    session.add(
        Hypothesis(
            id=hypothesis_id,
            team_id=team_id,
            thread_id=thread_id,
            statement="The query-relevant mechanism is supported by the source.",
            status="active",
            confidence="moderate",
            created_at=now,
            last_touched_at=now,
        )
    )
    return _Graph(team_id, policy_id, task_id, thread_id, hypothesis_id, domain)


def _add_signal(
    session: Session,
    *,
    graph: _Graph,
    snapshot_store: SnapshotStore,
    provider: _EmbeddingProvider,
    origin_url: str,
    content: str,
    source_type: str = "test_feed",
    indexed: bool = True,
    domain: str | None = None,
) -> Signal:
    raw = content.encode("utf-8")
    snapshot_ref, digest = snapshot_store.put(raw)
    signal = Signal(
        id=uuid4(),
        domain=domain or graph.domain,
        source_type=source_type,
        origin_url=origin_url,
        fetched_at=datetime.now(timezone.utc),
        content_hash=digest,
        snapshot_ref=snapshot_ref,
    )
    session.add(signal)
    session.flush()
    if indexed:
        chunks = chunk_source_text(raw)
        vectors = provider.embed(chunks).vectors
        for chunk_index, chunk_text in enumerate(chunks):
            session.add(
                KnowledgeChunk(
                    id=uuid4(),
                    signal_id=signal.id,
                    chunk_index=chunk_index,
                    chunk_text=chunk_text,
                    chunk_hash=text_hash(chunk_text),
                    source_snapshot_ref=snapshot_ref,
                    source_content_hash=digest,
                    chunking_version=CHUNKING_VERSION,
                    embedding=list(vectors[chunk_index]),
                    embedding_provider=provider.space.provider,
                    embedding_model=provider.space.model,
                    embedding_revision=provider.space.revision,
                    embedding_configuration=provider.space.configuration,
                    embedding_dimensions=provider.space.dimensions,
                    embedding_space_key=provider.space.key,
                )
            )
    return signal


def _add_evidence_link(
    session: Session,
    *,
    graph: _Graph,
    signal: Signal | None = None,
    outcome: Outcome | None = None,
    quote_text: str | None = None,
    quote_source_text: str | None = None,
    quote_start_override: int | None = None,
    created_at: datetime | None = None,
) -> EvidenceLink:
    if (signal is None) == (outcome is None):
        raise AssertionError("provide exactly one evidence source")
    source_kind = "signal" if signal is not None else "outcome"
    snapshot_ref = (
        signal.snapshot_ref
        if signal is not None
        else outcome.observation_snapshot_ref
    )
    snapshot_hash = (
        signal.content_hash if signal is not None else outcome.observation_hash
    )
    source_text = quote_source_text or ""
    if quote_text is not None and quote_start_override is None:
        if quote_source_text is None:
            raise AssertionError("quote_source_text required for a quote")
        quote_start = source_text.index(quote_text)
    else:
        quote_start = quote_start_override
    quote_end = (
        quote_start + len(quote_text)
        if quote_text is not None and quote_start is not None
        else None
    )
    link = EvidenceLink(
        id=uuid4(),
        team_id=graph.team_id,
        subject_kind="hypothesis",
        evaluation_id=None,
        hypothesis_id=graph.hypothesis_id,
        originating_task_id=graph.task_id,
        source_kind=source_kind,
        outcome_id=outcome.id if outcome is not None else None,
        signal_id=signal.id if signal is not None else None,
        snapshot_ref=snapshot_ref,
        snapshot_hash=snapshot_hash,
        stance="supports",
        quote_text=quote_text,
        quote_start=quote_start,
        quote_end=quote_end,
        reference_key=f"synthesis-{uuid4()}",
        created_at=(
            created_at if created_at is not None else datetime.now(timezone.utc)
        ),
        team_revision=0,
        epoch_id=None,
        accepted_at=None,
    )
    session.add(link)
    session.flush()
    return link


def _add_matched_disposition(
    session: Session,
    *,
    graph: _Graph,
    signal: Signal,
    thread_id: UUID | None = None,
) -> SignalDisposition:
    task_id = uuid4()
    session.add(
        Task(
            id=task_id,
            team_id=graph.team_id,
            task_type="triage_signal",
            signal_id=signal.id,
            identity_version="triage_identity_v1",
            status="pending",
            attempt_count=0,
            policy_version=1,
            allowed_writes=[],
            budget={},
        )
    )
    session.flush()
    disposition = SignalDisposition(
        id=uuid4(),
        team_id=graph.team_id,
        signal_id=signal.id,
        disposition="matched",
        thread_id=thread_id or graph.thread_id,
        duplicate_of_signal_id=None,
        reason_code=None,
        decided_by_task_id=task_id,
        identity_version="triage_identity_v1",
        created_at=datetime.now(timezone.utc),
    )
    session.add(disposition)
    session.flush()
    return disposition


def _retriever(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    provider: _EmbeddingProvider,
) -> GroundedSynthesisRetriever:
    return GroundedSynthesisRetriever(
        session_factory,
        snapshot_store,
        HybridKnowledgeRetriever(session_factory, snapshot_store, provider),
    )


def _add_confidence_change(
    session: Session,
    *,
    graph: _Graph,
    evidence_link: EvidenceLink,
    created_at: datetime,
) -> ConfidenceChange:
    change = ConfidenceChange(
        id=uuid4(),
        team_id=graph.team_id,
        hypothesis_id=graph.hypothesis_id,
        from_confidence="low",
        to_confidence="moderate",
        cause_kind="evidence",
        evidence_link_id=evidence_link.id,
        created_by_task_id=graph.task_id,
        idempotency_key=f"synthesis-confidence-{uuid4()}",
        team_revision=0,
        epoch_id=None,
        accepted_at=None,
        transition_ordinal=None,
        created_at=created_at,
    )
    session.add(change)
    session.flush()
    return change


def test_bounded_evidence_links_cover_sources_breadth_first(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    provider = _EmbeddingProvider()
    urls = [
        f"https://synthesis.example/balanced-window/{index}" for index in range(5)
    ]
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with session_factory.begin() as session:
        graph = _add_graph(
            session, allowed_sources=[(url, "test_feed") for url in urls]
        )
        signals = [
            _add_signal(
                session,
                graph=graph,
                snapshot_store=snapshot_store,
                provider=provider,
                origin_url=url,
                content=f"Source {index} queryanchor evidence. " * 8,
            )
            for index, url in enumerate(urls)
        ]
        links_by_signal = {}
        for source_index, signal in enumerate(signals):
            source_links = []
            for link_index in range(3):
                link = _add_evidence_link(
                    session,
                    graph=graph,
                    signal=signal,
                    created_at=base
                    + timedelta(minutes=source_index * 10 + link_index),
                )
                source_links.append(link)
            links_by_signal[signal.id] = source_links

    packet = _retriever(session_factory, snapshot_store, provider).retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query=_QUERY,
        budget=SynthesisRetrievalBudget(max_evidence_links=6),
    )
    selected_ids = {link.id for link in packet.evidence_links}
    selected_counts = {
        signal_id: sum(link.id in selected_ids for link in links)
        for signal_id, links in links_by_signal.items()
    }
    assert all(count >= 1 for count in selected_counts.values())
    assert selected_counts[signals[-1].id] == 2
    assert len(packet.evidence_links) == 6
    assert list(packet.evidence_links) == sorted(
        packet.evidence_links, key=lambda link: (link.created_at, link.id)
    )
    assert set(packet.retrieval_manifest.authorized_signal_ids) == {
        signal.id for signal in signals
    }


def test_bounded_evidence_links_preserve_confidence_references(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    provider = _EmbeddingProvider()
    urls = [
        f"https://synthesis.example/referenced-window/{index}" for index in range(3)
    ]
    base = datetime(2026, 2, 1, tzinfo=timezone.utc)
    with session_factory.begin() as session:
        graph = _add_graph(
            session, allowed_sources=[(url, "test_feed") for url in urls]
        )
        signals = [
            _add_signal(
                session,
                graph=graph,
                snapshot_store=snapshot_store,
                provider=provider,
                origin_url=url,
                content=f"Referenced source {index} queryanchor. " * 8,
            )
            for index, url in enumerate(urls)
        ]
        links_by_signal = {}
        for source_index, signal in enumerate(signals):
            source_links = []
            for link_index in range(2):
                link = _add_evidence_link(
                    session,
                    graph=graph,
                    signal=signal,
                    created_at=base
                    + timedelta(minutes=source_index * 10 + link_index),
                )
                source_links.append(link)
            links_by_signal[signal.id] = source_links
        referenced_link = links_by_signal[signals[0].id][-1]
        _add_confidence_change(
            session,
            graph=graph,
            evidence_link=referenced_link,
            created_at=base + timedelta(days=1),
        )

    packet = _retriever(session_factory, snapshot_store, provider).retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query=_QUERY,
        budget=SynthesisRetrievalBudget(max_evidence_links=3),
    )
    selected_ids = {link.id for link in packet.evidence_links}
    assert referenced_link.id in selected_ids
    assert all(
        any(link.id in selected_ids for link in links)
        for signal_id, links in links_by_signal.items()
        if signal_id != signals[0].id
    )
    assert all(
        change.evidence_link_id in selected_ids
        for change in packet.confidence_changes
        if change.evidence_link_id is not None
    )
    assert len(packet.evidence_links) == 3
    assert list(packet.evidence_links) == sorted(
        packet.evidence_links, key=lambda link: (link.created_at, link.id)
    )


def test_bounded_evidence_link_references_overflow_selects_newest_references(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    provider = _EmbeddingProvider()
    urls = [
        f"https://synthesis.example/reference-overflow/{index}" for index in range(4)
    ]
    base = datetime(2026, 3, 1, tzinfo=timezone.utc)
    with session_factory.begin() as session:
        graph = _add_graph(
            session, allowed_sources=[(url, "test_feed") for url in urls]
        )
        signals = [
            _add_signal(
                session,
                graph=graph,
                snapshot_store=snapshot_store,
                provider=provider,
                origin_url=url,
                content=f"Overflow source {index} queryanchor. " * 8,
            )
            for index, url in enumerate(urls)
        ]
        referenced_links = []
        for source_index, signal in enumerate(signals):
            link = _add_evidence_link(
                session,
                graph=graph,
                signal=signal,
                created_at=base + timedelta(minutes=source_index),
            )
            referenced_links.append(link)
            _add_confidence_change(
                session,
                graph=graph,
                evidence_link=link,
                created_at=base + timedelta(days=1, minutes=source_index),
            )

    packet = _retriever(session_factory, snapshot_store, provider).retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query=_QUERY,
        budget=SynthesisRetrievalBudget(max_evidence_links=2),
    )
    expected_ids = {
        referenced_links[-1].id,
        referenced_links[-2].id,
    }
    assert {link.id for link in packet.evidence_links} == expected_ids
    assert len(packet.evidence_links) == 2
    assert list(packet.evidence_links) == sorted(
        packet.evidence_links, key=lambda link: (link.created_at, link.id)
    )


def _unicode_source() -> tuple[str, str]:
    quote = "δ¹⁸O values shifted by ±26 at Kültepe/Kaneš"
    content = (
        "Background isotope series remain stable across the earlier deposits. "
        * 52
        + quote
        + " queryanchor "
        + "Subsequent stratigraphic measurements preserve the same ordering. "
        * 62
    )
    return content, quote


def test_budget_validation_rejects_bools_and_out_of_range_values() -> None:
    with pytest.raises(SynthesisRetrievalError, match="budget_max_signals_invalid"):
        SynthesisRetrievalBudget(max_signals=True)
    with pytest.raises(
        SynthesisRetrievalError,
        match="budget_max_total_excerpt_chars_invalid",
    ):
        SynthesisRetrievalBudget(max_total_excerpt_chars=499)
    with pytest.raises(
        SynthesisRetrievalError,
        match="budget_max_chars_per_signal_invalid",
    ):
        SynthesisRetrievalBudget(max_chars_per_signal=8_001)
    with pytest.raises(
        SynthesisRetrievalError,
        match="budget_min_excerpt_chars_invalid",
    ):
        SynthesisRetrievalBudget(max_chars_per_signal=200, min_excerpt_chars=201)
    with pytest.raises(
        SynthesisRetrievalError,
        match="budget_max_chunks_per_signal_invalid",
    ):
        SynthesisRetrievalBudget(max_chunks_per_signal=False)
    with pytest.raises(
        SynthesisRetrievalError,
        match="budget_max_evidence_links_invalid",
    ):
        SynthesisRetrievalBudget(max_evidence_links=257)
    with pytest.raises(
        SynthesisRetrievalError,
        match="budget_include_matched_dispositions_invalid",
    ):
        SynthesisRetrievalBudget(
            include_matched_dispositions=1  # type: ignore[arg-type]
        )
    with pytest.raises(
        SynthesisRetrievalError,
        match="budget_include_reviewed_update_threads_invalid",
    ):
        SynthesisRetrievalBudget(
            include_reviewed_update_threads=1  # type: ignore[arg-type]
        )


def test_happy_path_returns_verified_unicode_excerpt_and_deterministic_manifest(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    provider = _EmbeddingProvider()
    content, quote = _unicode_source()
    origin_url = "https://synthesis.example/happy"
    source_type = "test_feed"
    with session_factory.begin() as session:
        graph = _add_graph(
            session, allowed_sources=[(origin_url, source_type)]
        )
        signal = _add_signal(
            session,
            graph=graph,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=origin_url,
            content=content,
        )
        signal_link = _add_evidence_link(
            session,
            graph=graph,
            signal=signal,
            quote_text=quote,
            quote_source_text=content,
        )
        outcome_bytes = b"Independent laboratory outcome observation."
        outcome_ref, outcome_hash = snapshot_store.put(outcome_bytes)
        outcome = Outcome(
            id=uuid4(),
            team_id=graph.team_id,
            subject_kind="signal",
            subject_id=signal.id,
            outcome_type="experiment_observation",
            expected=None,
            observation_snapshot_ref=outcome_ref,
            observation_hash=outcome_hash,
            observed_at=datetime.now(timezone.utc),
            recorded_by_task_id=graph.task_id,
        )
        session.add(outcome)
        session.flush()
        outcome_link = _add_evidence_link(
            session,
            graph=graph,
            outcome=outcome,
        )
        session.add(
            ConfidenceChange(
                id=uuid4(),
                team_id=graph.team_id,
                hypothesis_id=graph.hypothesis_id,
                from_confidence="low",
                to_confidence="moderate",
                cause_kind="evidence",
                evidence_link_id=signal_link.id,
                created_by_task_id=graph.task_id,
                idempotency_key=f"synthesis-confidence-{uuid4()}",
                team_revision=0,
                epoch_id=None,
                accepted_at=None,
                transition_ordinal=None,
                created_at=datetime.now(timezone.utc),
            )
        )

    service = _retriever(session_factory, snapshot_store, provider)
    budget = SynthesisRetrievalBudget(
        max_signals=3,
        max_total_excerpt_chars=3_000,
        max_chars_per_signal=2_000,
        min_excerpt_chars=200,
    )
    packet = service.retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query=_QUERY,
        budget=budget,
    )
    repeated = service.retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query=_QUERY,
        budget=budget,
    )

    assert isinstance(packet, GroundedSynthesisPacket)
    assert packet.schema_version == "watch-grounded-synthesis-v1"
    assert packet.team_world_memory_revision == 0
    assert len(packet.hypotheses) == 1
    assert len(packet.evidence_links) == 2
    assert {row.id for row in packet.evidence_links} == {
        signal_link.id,
        outcome_link.id,
    }
    assert len(packet.confidence_changes) == 1
    assert len(packet.retrieved_signal_excerpts) == 1
    excerpt = packet.retrieved_signal_excerpts[0]
    assert excerpt.signal_id == signal.id
    assert excerpt.authorization_source == "evidence_link"
    assert excerpt.linked_evidence_link_ids == (signal_link.id,)
    assert excerpt.linked_hypothesis_ids == (graph.hypothesis_id,)
    assert excerpt.truncated is True
    assert excerpt.excerpt_start > 0
    assert excerpt.excerpt_end < excerpt.full_text_chars
    assert content[excerpt.excerpt_start : excerpt.excerpt_end] == excerpt.excerpt_text
    assert quote in excerpt.excerpt_text
    assert "δ¹⁸O" in excerpt.excerpt_text
    assert "±26" in excerpt.excerpt_text
    assert "Kültepe/Kaneš" in excerpt.excerpt_text
    assert excerpt.matched_chunk_indices
    assert packet.retrieval_manifest.authorized_signal_ids == (signal.id,)
    assert packet.retrieval_manifest.retrieved_signal_ids == (signal.id,)
    assert packet.retrieval_manifest.omitted_signals == ()
    assert packet.retrieval_manifest.total_excerpt_chars == len(excerpt.excerpt_text)
    assert (
        packet.retrieval_manifest.manifest_sha256
        == repeated.retrieval_manifest.manifest_sha256
    )
    json.dumps(packet.to_dict(), ensure_ascii=False)


def test_empty_thread_returns_a_valid_empty_packet(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    provider = _EmbeddingProvider()
    with session_factory.begin() as session:
        graph = _add_graph(session, allowed_sources=[])
    with session_factory.begin() as session:
        # Remove the fixture hypothesis to exercise a truly empty Thread.
        session.execute(
            text("DELETE FROM hypotheses WHERE id = :id"),
            {"id": graph.hypothesis_id},
        )
    packet = _retriever(session_factory, snapshot_store, provider).retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query=_QUERY,
    )
    assert packet.hypotheses == ()
    assert packet.evidence_links == ()
    assert packet.confidence_changes == ()
    assert packet.retrieved_signal_excerpts == ()
    assert packet.retrieval_manifest.authorized_signal_ids == ()
    assert packet.retrieval_manifest.retrieved_signal_ids == ()
    assert packet.retrieval_manifest.omitted_signals == ()
    assert packet.retrieval_manifest.total_excerpt_chars == 0


def test_matched_disposition_authorization_source_and_opt_out(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    provider = _EmbeddingProvider()
    linked_url = "https://synthesis.example/linked"
    matched_url = "https://synthesis.example/matched-only"
    with session_factory.begin() as session:
        graph = _add_graph(
            session,
            allowed_sources=[
                (linked_url, "test_feed"),
                (matched_url, "test_feed"),
            ],
        )
        linked = _add_signal(
            session,
            graph=graph,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=linked_url,
            content="Linked evidence says queryanchor remains supported.",
        )
        _add_evidence_link(session, graph=graph, signal=linked)
        matched_only = _add_signal(
            session,
            graph=graph,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=matched_url,
            content="Matched disposition source says queryanchor is relevant.",
        )
        _add_matched_disposition(session, graph=graph, signal=linked)
        _add_matched_disposition(session, graph=graph, signal=matched_only)

    service = _retriever(session_factory, snapshot_store, provider)
    included = service.retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query=_QUERY,
        budget=SynthesisRetrievalBudget(include_matched_dispositions=True),
    )
    excluded = service.retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query=_QUERY,
        budget=SynthesisRetrievalBudget(include_matched_dispositions=False),
    )
    authorization_by_id = {
        value.signal_id: value.authorization_source
        for value in included.retrieved_signal_excerpts
    }
    assert authorization_by_id == {
        linked.id: "both",
        matched_only.id: "matched_disposition",
    }
    assert included.retrieval_manifest.authorized_signal_ids == tuple(
        sorted((linked.id, matched_only.id), key=str)
    )
    assert linked.id in excluded.retrieval_manifest.authorized_signal_ids
    assert matched_only.id not in excluded.retrieval_manifest.authorized_signal_ids
    assert {
        value.signal_id: value.authorization_source
        for value in excluded.retrieved_signal_excerpts
    } == {linked.id: "evidence_link"}


def test_signals_referenced_beyond_evidence_packet_cap_remain_authorized_and_attributed(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    provider = _EmbeddingProvider()
    first_url = "https://synthesis.example/bounded-link-first"
    second_url = "https://synthesis.example/bounded-link-second"
    with session_factory.begin() as session:
        graph = _add_graph(
            session,
            allowed_sources=[
                (first_url, "test_feed"),
                (second_url, "test_feed"),
            ],
        )
        first_signal = _add_signal(
            session,
            graph=graph,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=first_url,
            content="First queryanchor source remains relevant.",
        )
        second_signal = _add_signal(
            session,
            graph=graph,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=second_url,
            content="Second queryanchor source remains relevant.",
        )
        first_link = _add_evidence_link(
            session, graph=graph, signal=first_signal
        )
        second_link = _add_evidence_link(
            session, graph=graph, signal=second_signal
        )

    packet = _retriever(session_factory, snapshot_store, provider).retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query=_QUERY,
        budget=SynthesisRetrievalBudget(max_evidence_links=1),
    )
    assert len(packet.evidence_links) == 1
    assert packet.retrieval_manifest.authorized_signal_ids == tuple(
        sorted((first_signal.id, second_signal.id), key=str)
    )
    assert set(packet.retrieval_manifest.retrieved_signal_ids) == {
        first_signal.id,
        second_signal.id,
    }
    linked_ids = {
        excerpt.signal_id: set(excerpt.linked_evidence_link_ids)
        for excerpt in packet.retrieved_signal_excerpts
    }
    assert linked_ids == {
        first_signal.id: {first_link.id},
        second_signal.id: {second_link.id},
    }


def test_cross_team_and_same_team_off_thread_signals_never_enter_allowlist(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    provider = _EmbeddingProvider()
    common_text = "Identical queryanchor evidence with cosine similarity one."
    urls = [
        "https://synthesis.example/team-a-thread-a",
        "https://synthesis.example/team-a-thread-b",
        "https://synthesis.example/team-a-unlinked",
        "https://synthesis.example/team-b-thread",
    ]
    with session_factory.begin() as session:
        graph_a = _add_graph(
            session,
            allowed_sources=[(url, "test_feed") for url in urls],
            domain="shared-science-domain",
        )
        graph_b = _add_graph(
            session,
            allowed_sources=[(urls[3], "test_feed")],
            domain="shared-science-domain",
        )
        signal_a = _add_signal(
            session,
            graph=graph_a,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=urls[0],
            content=common_text,
        )
        _add_evidence_link(session, graph=graph_a, signal=signal_a)

        off_thread_id, off_hypothesis_id = uuid4(), uuid4()
        now = datetime.now(timezone.utc)
        session.add(
            Thread(
                id=off_thread_id,
                team_id=graph_a.team_id,
                domain=graph_a.domain,
                title="Another Thread in the same Team",
                status="active",
                created_at=now,
                last_updated_at=now,
            )
        )
        session.flush()
        session.add(
            Hypothesis(
                id=off_hypothesis_id,
                team_id=graph_a.team_id,
                thread_id=off_thread_id,
                statement="A separate same-Team hypothesis.",
                status="active",
                confidence="moderate",
                created_at=now,
                last_touched_at=now,
            )
        )
        session.flush()
        off_thread_graph = _Graph(
            graph_a.team_id,
            graph_a.policy_id,
            graph_a.task_id,
            off_thread_id,
            off_hypothesis_id,
            graph_a.domain,
        )
        signal_off_thread = _add_signal(
            session,
            graph=graph_a,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=urls[1],
            content=common_text,
        )
        _add_evidence_link(
            session, graph=off_thread_graph, signal=signal_off_thread
        )
        signal_unlinked = _add_signal(
            session,
            graph=graph_a,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=urls[2],
            content=common_text,
        )
        signal_team_b = _add_signal(
            session,
            graph=graph_b,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=urls[3],
            content=common_text,
        )
        _add_evidence_link(session, graph=graph_b, signal=signal_team_b)

    packet = _retriever(session_factory, snapshot_store, provider).retrieve(
        team_id=graph_a.team_id,
        thread_id=graph_a.thread_id,
        query=_QUERY,
    )
    assert packet.retrieval_manifest.authorized_signal_ids == (signal_a.id,)
    assert packet.retrieval_manifest.retrieved_signal_ids == (signal_a.id,)
    assert {value.signal_id for value in packet.retrieved_signal_excerpts} == {
        signal_a.id
    }
    assert signal_off_thread.id not in packet.retrieval_manifest.authorized_signal_ids
    assert signal_unlinked.id not in packet.retrieval_manifest.authorized_signal_ids
    assert signal_team_b.id not in packet.retrieval_manifest.authorized_signal_ids

    for unauthorized_id in (
        signal_off_thread.id,
        signal_unlinked.id,
        signal_team_b.id,
        uuid4(),
    ):
        with pytest.raises(
            SynthesisRetrievalError, match="focus_signal_unauthorized"
        ):
            _retriever(session_factory, snapshot_store, provider).retrieve(
                team_id=graph_a.team_id,
                thread_id=graph_a.thread_id,
                query=_QUERY,
                focus_signal_ids=(unauthorized_id,),
            )


@pytest.mark.parametrize(
    "tamper", ["tampered_snapshot", "missing_snapshot", "quote_offset"]
)
def test_snapshot_and_quote_integrity_fail_closed(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    tamper: str,
) -> None:
    provider = _EmbeddingProvider()
    url = f"https://synthesis.example/integrity/{tamper}"
    source_text = "Integrity source quote and queryanchor are canonical."
    quote = "source quote"
    with session_factory.begin() as session:
        graph = _add_graph(
            session, allowed_sources=[(url, "test_feed")]
        )
        signal = _add_signal(
            session,
            graph=graph,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=url,
            content=source_text,
        )
        link = _add_evidence_link(
            session,
            graph=graph,
            signal=signal,
            quote_text=quote,
            quote_source_text=source_text,
            quote_start_override=source_text.index(quote)
            + (1 if tamper == "quote_offset" else 0),
        )

    if tamper == "tampered_snapshot":
        digest = signal.snapshot_ref.rsplit("/", 1)[1]
        snapshot_path = snapshot_store._path_for_digest(digest)
        snapshot_path.write_bytes(b"tampered bytes")
    elif tamper == "missing_snapshot":
        digest = signal.snapshot_ref.rsplit("/", 1)[1]
        snapshot_store._path_for_digest(digest).unlink()

    with pytest.raises(SynthesisRetrievalError):
        _retriever(session_factory, snapshot_store, provider).retrieve(
            team_id=graph.team_id,
            thread_id=graph.thread_id,
            query=_QUERY,
        )
    assert link.id


def test_omission_reasons_partition_and_centered_char_budget(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    provider = _EmbeddingProvider()
    allowed = [
        ("https://synthesis.example/char-1", "test_feed"),
        ("https://synthesis.example/char-2", "test_feed"),
        ("https://synthesis.example/char-3", "test_feed"),
        ("https://synthesis.example/not-indexed", "test_feed"),
    ]
    denied_url = "https://outside.example/not-authorized"
    with session_factory.begin() as session:
        graph = _add_graph(session, allowed_sources=allowed)
        indexed_signals = []
        for index, (url, _) in enumerate(allowed[:3]):
            text_value = (
                f"Signal {index} queryanchor "
                + ("measurement background " * 28)
            )
            signal = _add_signal(
                session,
                graph=graph,
                snapshot_store=snapshot_store,
                provider=provider,
                origin_url=url,
                content=text_value,
            )
            _add_evidence_link(session, graph=graph, signal=signal)
            indexed_signals.append(signal)

        not_indexed = _add_signal(
            session,
            graph=graph,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=allowed[3][0],
            content="Canonical but not indexed queryanchor source.",
            indexed=False,
        )
        _add_evidence_link(session, graph=graph, signal=not_indexed)

        unauthorized = _add_signal(
            session,
            graph=graph,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=denied_url,
            content="Outside the current policy queryanchor source.",
        )
        _add_matched_disposition(session, graph=graph, signal=unauthorized)
        # Evidence verification reads this snapshot before policy authorization;
        # the catalog must not expose its text metadata afterward.
        _add_evidence_link(session, graph=graph, signal=unauthorized)

    service = _retriever(session_factory, snapshot_store, provider)
    packet = service.retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query=_QUERY,
        budget=SynthesisRetrievalBudget(
            max_signals=6,
            max_total_excerpt_chars=500,
            max_chars_per_signal=300,
            min_excerpt_chars=200,
        ),
    )
    manifest = packet.retrieval_manifest
    omitted = {value.signal_id: value.reason for value in manifest.omitted_signals}
    assert omitted[unauthorized.id] == "policy_unauthorized"
    assert omitted[not_indexed.id] == "not_indexed"
    catalog_by_id = {
        value.signal_id: value for value in packet.authorized_signal_catalog
    }
    assert catalog_by_id[unauthorized.id].snapshot_header == ""
    assert catalog_by_id[unauthorized.id].full_text_chars == 0
    assert catalog_by_id[unauthorized.id].omission_reason == "policy_unauthorized"
    assert catalog_by_id[not_indexed.id].snapshot_header == ""
    assert catalog_by_id[not_indexed.id].full_text_chars == 0
    assert catalog_by_id[not_indexed.id].omission_reason == "not_indexed"
    assert sum(1 for value in packet.retrieved_signal_excerpts) == 2
    assert sum(
        1
        for value in packet.retrieved_signal_excerpts
        if len(value.excerpt_text) == 300
    ) == 1
    assert manifest.total_excerpt_chars == 500
    assert any(
        value.reason == "char_budget_exceeded"
        for value in manifest.omitted_signals
    )
    retrieved_set = set(manifest.retrieved_signal_ids)
    omitted_set = {value.signal_id for value in manifest.omitted_signals}
    assert retrieved_set.isdisjoint(omitted_set)
    assert retrieved_set | omitted_set == set(manifest.authorized_signal_ids)

    for excerpt in packet.retrieved_signal_excerpts:
        full = snapshot_store.read(excerpt.snapshot_ref).decode("utf-8")
        assert full[excerpt.excerpt_start : excerpt.excerpt_end] == excerpt.excerpt_text
        assert excerpt.truncated is True

    rank_packet = service.retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query=_QUERY,
        budget=SynthesisRetrievalBudget(max_signals=1),
    )
    rank_reasons = {
        value.reason for value in rank_packet.retrieval_manifest.omitted_signals
    }
    assert "rank_cutoff" in rank_reasons


def test_watch_runtime_select_only_login_executes_read_only_retrieval(
    database_engine: Engine,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    runtime_password = os.environ.get("WATCH_RUNTIME_PASSWORD")
    if not runtime_password:
        pytest.skip("WATCH_RUNTIME_PASSWORD is not configured")
    provider = _EmbeddingProvider()
    url = "https://synthesis.example/watch-runtime"
    with session_factory.begin() as session:
        graph = _add_graph(session, allowed_sources=[(url, "test_feed")])
        signal = _add_signal(
            session,
            graph=graph,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=url,
            content="watch_runtime can read queryanchor source text.",
        )
        _add_evidence_link(session, graph=graph, signal=signal)

    before_count = 0
    with session_factory() as session:
        before_count = int(
            session.scalar(select(func.count()).select_from(EvidenceLink)) or 0
        )

    runtime_engine = create_engine(
        database_engine.url.set(
            username="watch_runtime",
            password=runtime_password,
        )
    )
    readonly_statements: list[str] = []

    def observe_readonly_statement(
        connection, cursor, statement, parameters, context, executemany
    ) -> None:
        if statement.strip().upper() == "SET TRANSACTION READ ONLY":
            readonly_statements.append(statement)

    event.listen(runtime_engine, "before_cursor_execute", observe_readonly_statement)
    try:
        with runtime_engine.connect() as connection:
            role = connection.execute(
                text(
                    "SELECT current_user, roles.rolsuper, "
                    "has_table_privilege(current_user, 'public.signals', 'INSERT'), "
                    "has_table_privilege(current_user, 'public.signals', 'UPDATE'), "
                    "has_table_privilege(current_user, 'public.signals', 'DELETE') "
                    "FROM pg_roles AS roles WHERE roles.rolname = current_user"
                )
            ).one()
            assert role[0] == "watch_runtime"
            assert role[1] is False
            assert role[2:] == (False, False, False)

        runtime_factory = sessionmaker(runtime_engine, expire_on_commit=False)
        packet = _retriever(
            runtime_factory, snapshot_store, provider
        ).retrieve(
            team_id=graph.team_id,
            thread_id=graph.thread_id,
            query=_QUERY,
        )
        assert packet.retrieval_manifest.retrieved_signal_ids == (signal.id,)
        assert readonly_statements == ["SET TRANSACTION READ ONLY"]
        with session_factory() as session:
            after_count = int(
                session.scalar(select(func.count()).select_from(EvidenceLink)) or 0
            )
        assert after_count == before_count
    finally:
        event.remove(
            runtime_engine,
            "before_cursor_execute",
            observe_readonly_statement,
        )
        runtime_engine.dispose()


def _plain_raw_offset_map_for_test(full_text: str) -> list[int]:
    offsets: list[int] = []
    pending_space: int | None = None
    emitted = False
    start = 1 if full_text.startswith("\ufeff") else 0
    for raw_index in range(start, len(full_text)):
        character = full_text[raw_index]
        if re.fullmatch(r"\s", character) is not None:
            if emitted and pending_space is None:
                pending_space = raw_index
            continue
        if pending_space is not None:
            offsets.append(pending_space)
            pending_space = None
        offsets.append(raw_index)
        emitted = True
    return offsets


def test_retrieval_audit_separates_execution_gaps_from_retrieval_misses() -> None:
    retrieved_relevant, omitted_relevant, not_authorized, irrelevant = (
        uuid4() for _ in range(4)
    )
    manifest = SynthesisRetrievalManifest(
        authorized_signal_ids=tuple(
            sorted((retrieved_relevant, omitted_relevant), key=str)
        ),
        retrieved_signal_ids=(retrieved_relevant, irrelevant),
        omitted_signals=(
            OmittedSignalRecord(
                signal_id=omitted_relevant,
                authorization_source="evidence_link",
                reason="rank_cutoff",
                retrieval_score=None,
            ),
        ),
        total_excerpt_chars=100,
        max_signals=6,
        max_total_excerpt_chars=12_000,
        max_chars_per_signal=2_500,
        embedding_space_key="sha256:" + "a" * 64,
        manifest_sha256="sha256:" + "b" * 64,
    )
    result = evaluate_retrieval_audit(
        manifest,
        (retrieved_relevant, omitted_relevant, not_authorized),
    )
    assert isinstance(result, RetrievalAuditResult)
    assert result.retrieved_relevant_ids == (retrieved_relevant,)
    assert result.missed_not_authorized_ids == (not_authorized,)
    assert result.missed_omitted_by_retriever == (
        (omitted_relevant, "rank_cutoff"),
    )
    assert result.retrieved_irrelevant_ids == (irrelevant,)
    assert result.retrieval_recall == pytest.approx(1 / 3)
    assert result.retrieval_precision == pytest.approx(1 / 2)
    assert result.authorized_coverage == pytest.approx(2 / 3)
    json.dumps(result.to_dict())


@pytest.mark.parametrize("is_long", [False, True])
def test_plain_text_paragraph_excerpt_maps_normalized_unicode_to_raw_offsets(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    is_long: bool,
) -> None:
    provider = _EmbeddingProvider()
    anchor = "δ¹⁸O values shifted by ±26 at Kültepe/Kaneš queryanchor"
    if is_long:
        prefix = (
            "\ufeffTitle: isotope paper\n\n"
            + ("Earlier deposits   preserve stable isotope ratios.\r\n" * 55)
        )
        prefix_normalized_length = len(
            normalize_source_text(prefix.encode("utf-8"))
        )
        target_chunk_index = (
            prefix_normalized_length // CHUNK_STEP_CHARACTERS
        ) + 1
        target_center = (
            target_chunk_index * CHUNK_STEP_CHARACTERS
            + CHUNK_STEP_CHARACTERS // 2
        )
        padding = max(
            0,
            target_center - prefix_normalized_length - len(anchor) // 2,
        )
        content = (
            prefix
            + ("P" * padding)
            + " "
            + anchor
            + "\n\n"
            + ("Later measurements   remain consistent.\r\n" * 55)
        )
    else:
        content = (
            "\ufeffTitle: short isotope paper\n\n"
            "Repeated   spaces and CRLF\r\n"
            + anchor
            + "\n\nEnd of short paper."
        )

    raw_bytes = content.encode("utf-8")
    chunks = chunk_source_text(raw_bytes)
    target_indices = tuple(
        index for index, chunk in enumerate(chunks) if "queryanchor" in chunk
    )
    assert target_indices

    url = f"https://synthesis.example/plain-offsets/{is_long}"
    with session_factory.begin() as session:
        graph = _add_graph(
            session, allowed_sources=[(url, "test_feed")]
        )
        signal = _add_signal(
            session,
            graph=graph,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=url,
            content=content,
        )
        _add_evidence_link(session, graph=graph, signal=signal)

    packet = _retriever(session_factory, snapshot_store, provider).retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query=_QUERY,
        budget=SynthesisRetrievalBudget(
            max_signals=1,
            max_total_excerpt_chars=1_200,
            max_chars_per_signal=700,
            min_excerpt_chars=200,
        ),
    )
    excerpt = packet.retrieved_signal_excerpts[0]
    full_text = raw_bytes.decode("utf-8")
    assert excerpt.truncated is is_long
    assert (
        full_text[excerpt.excerpt_start : excerpt.excerpt_end]
        == excerpt.excerpt_text
    )
    assert "queryanchor" in excerpt.excerpt_text
    assert "δ¹⁸O" in excerpt.excerpt_text
    assert "±26" in excerpt.excerpt_text
    assert "Kültepe/Kaneš" in excerpt.excerpt_text

    if is_long:
        raw_offset_map = _plain_raw_offset_map_for_test(full_text)
        actual_center = (excerpt.excerpt_start + excerpt.excerpt_end) // 2
        expected_centers = [
            raw_offset_map[
                min(
                    (2 * index * CHUNK_STEP_CHARACTERS + len(chunks[index])) // 2,
                    len(raw_offset_map) - 1,
                )
            ]
            for index in excerpt.matched_chunk_indices
        ]
        assert min(abs(actual_center - center) for center in expected_centers) <= 1
        assert len(excerpt.excerpt_text) == 700
    else:
        assert excerpt.excerpt_start == 0
        assert excerpt.excerpt_end == len(full_text)
        assert excerpt.excerpt_text == full_text


def test_html_snapshot_excerpt_uses_exact_raw_offsets_after_tag_stripping(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    provider = _EmbeddingProvider()
    middle = "δ¹⁸O evidence at ±26 from Kültepe/Kaneš queryanchor"
    content = (
        "<html><body><h1>Title: HTML isotope record</h1>"
        + "".join(
            "<p>Earlier observations    remain stable and comparable.</p>"
            for _ in range(45)
        )
        + f"<p>{middle}</p>"
        + "".join(
            "<p>Later observations    preserve the same chronology.</p>"
            for _ in range(45)
        )
        + "</body></html>"
    )
    url = "https://synthesis.example/html-offsets"
    with session_factory.begin() as session:
        graph = _add_graph(
            session, allowed_sources=[(url, "test_feed")]
        )
        signal = _add_signal(
            session,
            graph=graph,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=url,
            content=content,
        )
        _add_evidence_link(session, graph=graph, signal=signal)

    packet = _retriever(session_factory, snapshot_store, provider).retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query=_QUERY,
        budget=SynthesisRetrievalBudget(
            max_signals=1,
            max_total_excerpt_chars=1_200,
            max_chars_per_signal=1_000,
            min_excerpt_chars=200,
        ),
    )
    excerpt = packet.retrieved_signal_excerpts[0]
    assert excerpt.truncated is True
    assert content[excerpt.excerpt_start : excerpt.excerpt_end] == excerpt.excerpt_text
    assert "queryanchor" in excerpt.excerpt_text
    assert "δ¹⁸O" in excerpt.excerpt_text
    assert "±26" in excerpt.excerpt_text
    assert "Kültepe/Kaneš" in excerpt.excerpt_text


@pytest.mark.parametrize("tamper", ["tampered_snapshot", "missing_snapshot"])
def test_matched_disposition_only_snapshot_integrity_fails_closed(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    tamper: str,
) -> None:
    provider = _EmbeddingProvider()
    url = f"https://synthesis.example/matched-integrity/{tamper}"
    with session_factory.begin() as session:
        graph = _add_graph(
            session, allowed_sources=[(url, "test_feed")]
        )
        signal = _add_signal(
            session,
            graph=graph,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=url,
            content="Matched-only queryanchor source must be verified.",
        )
        _add_matched_disposition(session, graph=graph, signal=signal)

    if tamper == "tampered_snapshot":
        digest = signal.snapshot_ref.rsplit("/", 1)[1]
        snapshot_store._path_for_digest(digest).write_bytes(b"tampered bytes")
    else:
        digest = signal.snapshot_ref.rsplit("/", 1)[1]
        snapshot_store._path_for_digest(digest).unlink()

    with pytest.raises(SynthesisRetrievalError):
        _retriever(session_factory, snapshot_store, provider).retrieve(
            team_id=graph.team_id,
            thread_id=graph.thread_id,
            query=_QUERY,
        )


def test_stale_chunking_version_is_classified_as_not_indexed(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    provider = _EmbeddingProvider()
    url = "https://synthesis.example/stale-chunking-version"
    with session_factory.begin() as session:
        graph = _add_graph(
            session, allowed_sources=[(url, "test_feed")]
        )
        signal = _add_signal(
            session,
            graph=graph,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=url,
            content="Stale chunking version queryanchor source.",
        )
        _add_evidence_link(session, graph=graph, signal=signal)
        chunks = list(
            session.scalars(
                select(KnowledgeChunk).where(KnowledgeChunk.signal_id == signal.id)
            )
        )
        assert chunks
        for chunk in chunks:
            chunk.chunking_version = f"{CHUNKING_VERSION}-stale"

    packet = _retriever(session_factory, snapshot_store, provider).retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query=_QUERY,
    )
    omitted = {
        value.signal_id: value.reason
        for value in packet.retrieval_manifest.omitted_signals
    }
    assert omitted[signal.id] == "not_indexed"
    assert all(
        value.reason != "rank_cutoff"
        for value in packet.retrieval_manifest.omitted_signals
    )

def _add_reviewed_update_event(
    session: Session,
    *,
    team_id: UUID,
    thread_id: UUID,
    signal_id: UUID,
    status: str = "done",
) -> Task:
    now = datetime.now(timezone.utc)
    task = Task(
        id=uuid4(),
        team_id=team_id,
        task_type="update_thread",
        status=status,
        attempt_count=1,
        policy_version=1,
        allowed_writes=["EvidenceLink", "Hypothesis", "ConfidenceChange"],
        budget={"max_tool_calls": 0, "max_cost_usd": 0.02},
        completed_at=now if status == "done" else None,
    )
    session.add(task)
    session.flush()
    session.add(
        Event(
            id=uuid4(),
            task_id=task.id,
            type="update_thread_requested",
            payload={
                "team_id": str(team_id),
                "thread_id": str(thread_id),
                "signal_id": str(signal_id),
                "proposals": [],
            },
            created_at=now,
        )
    )
    return task


def test_reviewed_update_thread_authorization_and_opt_out(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    provider = _EmbeddingProvider()
    urls = [f"https://synthesis.example/reviewed/{i}" for i in range(7)]
    with session_factory.begin() as session:
        graph = _add_graph(
            session, allowed_sources=[(url, "test_feed") for url in urls]
        )
        signals = [
            _add_signal(
                session,
                graph=graph,
                snapshot_store=snapshot_store,
                provider=provider,
                origin_url=url,
                content=f"Reviewed source {i} queryanchor. " * 8,
            )
            for i, url in enumerate(urls)
        ]
        _add_reviewed_update_event(
            session, team_id=graph.team_id, thread_id=graph.thread_id,
            signal_id=signals[0].id, status="done"
        )
        _add_reviewed_update_event(
            session, team_id=graph.team_id, thread_id=graph.thread_id,
            signal_id=signals[1].id, status="pending"
        )
        _add_reviewed_update_event(
            session, team_id=graph.team_id, thread_id=graph.thread_id,
            signal_id=signals[2].id, status="failed"
        )
        _add_reviewed_update_event(
            session, team_id=graph.team_id, thread_id=graph.thread_id,
            signal_id=signals[3].id, status="running"
        )
        _add_reviewed_update_event(
            session, team_id=graph.team_id, thread_id=uuid4(),
            signal_id=signals[4].id, status="done"
        )
        _add_evidence_link(session, graph=graph, signal=signals[6])
        _add_reviewed_update_event(
            session, team_id=graph.team_id, thread_id=graph.thread_id,
            signal_id=signals[6].id, status="done"
        )
        other_graph = _add_graph(
            session, allowed_sources=[(urls[5], "test_feed")]
        )
        _add_reviewed_update_event(
            session, team_id=other_graph.team_id, thread_id=other_graph.thread_id,
            signal_id=signals[5].id, status="done"
        )

    service = _retriever(session_factory, snapshot_store, provider)
    included = service.retrieve(
        team_id=graph.team_id, thread_id=graph.thread_id, query=_QUERY
    )
    by_id = {
        value.signal_id: value.authorization_source
        for value in included.retrieved_signal_excerpts
    }
    assert by_id[signals[0].id] == "reviewed_update_thread"
    assert by_id[signals[6].id] == "multiple"
    for signal in signals[1:6]:
        assert signal.id not in included.retrieval_manifest.authorized_signal_ids

    excluded = service.retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query=_QUERY,
        budget=SynthesisRetrievalBudget(include_reviewed_update_threads=False),
    )
    assert excluded.retrieval_manifest.authorized_signal_ids == (signals[6].id,)
    assert {
        value.signal_id: value.authorization_source
        for value in excluded.retrieved_signal_excerpts
    } == {signals[6].id: "evidence_link"}


def test_reviewed_update_thread_cross_domain_signal_fails_closed(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    provider = _EmbeddingProvider()
    url = "https://synthesis.example/reviewed-domain-tamper"
    with session_factory.begin() as session:
        graph = _add_graph(session, allowed_sources=[(url, "test_feed")])
        signal = _add_signal(
            session,
            graph=graph,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=url,
            content="Reviewed source queryanchor.",
            domain="tampered-other-domain",
        )
        _add_reviewed_update_event(
            session, team_id=graph.team_id, thread_id=graph.thread_id,
            signal_id=signal.id
        )
    with pytest.raises(
        SynthesisRetrievalError, match="reviewed_signal_domain_mismatch"
    ):
        _retriever(session_factory, snapshot_store, provider).retrieve(
            team_id=graph.team_id, thread_id=graph.thread_id, query=_QUERY
        )


def test_focus_signal_ids_pin_low_ranked_signals_and_recover_missing_initial_passage(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _EmbeddingProvider()
    urls = [f"https://synthesis.example/focus/{i}" for i in range(7)]
    with session_factory.begin() as session:
        graph = _add_graph(
            session, allowed_sources=[(url, "test_feed") for url in urls]
        )
        signals = []
        for index, url in enumerate(urls):
            signal = _add_signal(
                session,
                graph=graph,
                snapshot_store=snapshot_store,
                provider=provider,
                origin_url=url,
                content=(f"Document {index} unicode δ¹⁸O queryanchor. " * 24),
            )
            _add_evidence_link(session, graph=graph, signal=signal)
            signals.append(signal)

    ordered = sorted((value.id for value in signals), key=str, reverse=True)
    focus = (ordered[0], ordered[1])
    service = _retriever(session_factory, snapshot_store, provider)
    knowledge_retriever = service._knowledge_retriever
    original = knowledge_retriever.retrieve_domain_passages_for_signals
    calls = 0

    def omit_last_from_initial(team_id, query, *, signal_ids, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return original(
                team_id, query,
                signal_ids=[sid for sid in signal_ids if sid != focus[0]],
                **kwargs,
            )
        return original(team_id, query, signal_ids=signal_ids, **kwargs)

    monkeypatch.setattr(
        knowledge_retriever,
        "retrieve_domain_passages_for_signals",
        omit_last_from_initial,
    )
    packet = service.retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query=_QUERY,
        budget=SynthesisRetrievalBudget(max_signals=2),
        focus_signal_ids=focus,
    )
    assert tuple(value.signal_id for value in packet.retrieved_signal_excerpts) == focus
    assert packet.retrieval_manifest.focus_signal_ids == focus
    assert packet.retrieval_manifest.to_dict()["focus_signal_ids"] == [
        str(value) for value in focus
    ]
    for excerpt in packet.retrieved_signal_excerpts:
        full_text = snapshot_store.read(excerpt.snapshot_ref).decode("utf-8")
        assert (
            full_text[excerpt.excerpt_start:excerpt.excerpt_end]
            == excerpt.excerpt_text
        )
    assert calls == 2

    def no_passages(team_id, query, *, signal_ids, **kwargs):
        return ()

    monkeypatch.setattr(
        knowledge_retriever, "retrieve_domain_passages_for_signals", no_passages
    )
    empty_packet = service.retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query=_QUERY,
        budget=SynthesisRetrievalBudget(max_signals=1),
        focus_signal_ids=(focus[0],),
    )
    empty_excerpt = empty_packet.retrieved_signal_excerpts[0]
    empty_full_text = snapshot_store.read(empty_excerpt.snapshot_ref).decode("utf-8")
    assert empty_excerpt.retrieval_score == 0.0
    assert empty_excerpt.matched_chunk_indices == ()
    assert empty_excerpt.excerpt_start == 0
    assert empty_excerpt.excerpt_text == empty_full_text[:2_500]
    assert empty_excerpt.truncated is (len(empty_full_text) > 2_500)


def test_focus_signal_ids_fail_closed_and_validate_before_embedding(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    provider = _EmbeddingProvider()
    url = "https://synthesis.example/focus-authorization"
    with session_factory.begin() as session:
        graph = _add_graph(session, allowed_sources=[(url, "test_feed")])
    service = _retriever(session_factory, snapshot_store, provider)
    before = len(provider.calls)
    with pytest.raises(
        SynthesisRetrievalError, match="focus_signal_ids_exceed_max_signals"
    ):
        service.retrieve(
            team_id=graph.team_id,
            thread_id=graph.thread_id,
            query=_QUERY,
            budget=SynthesisRetrievalBudget(max_signals=1),
            focus_signal_ids=(uuid4(), uuid4()),
        )
    assert len(provider.calls) == before
    with pytest.raises(SynthesisRetrievalError, match="focus_signal_unauthorized"):
        service.retrieve(
            team_id=graph.team_id,
            thread_id=graph.thread_id,
            query=_QUERY,
            focus_signal_ids=(uuid4(),),
        )


def test_not_indexed_focused_signal_remains_omitted(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    provider = _EmbeddingProvider()
    url = "https://synthesis.example/focus-not-indexed"
    with session_factory.begin() as session:
        graph = _add_graph(session, allowed_sources=[(url, "test_feed")])
        signal = _add_signal(
            session,
            graph=graph,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=url,
            content="Canonical unindexed queryanchor source.",
            indexed=False,
        )
        _add_evidence_link(session, graph=graph, signal=signal)
    packet = _retriever(session_factory, snapshot_store, provider).retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query=_QUERY,
        focus_signal_ids=(signal.id,),
    )
    omitted = {
        value.signal_id: value.reason
        for value in packet.retrieval_manifest.omitted_signals
    }
    assert omitted[signal.id] == "not_indexed"
    assert packet.retrieval_manifest.retrieved_signal_ids == ()
    assert packet.retrieval_manifest.authorized_signal_ids == (signal.id,)
    assert (
        set(packet.retrieval_manifest.retrieved_signal_ids) | set(omitted)
        == set(packet.retrieval_manifest.authorized_signal_ids)
    )



def test_authorized_signal_catalog_is_complete_sorted_and_independent_of_excerpt_budget(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    provider = _EmbeddingProvider()
    standard_url = "https://synthesis.example/catalog/standard"
    reviewed_url = "https://synthesis.example/catalog/reviewed"
    standard_content = (
        "Standard source header queryanchor.\n"
        "The source body contains supporting detail."
    )
    reviewed_content = (
        f"[M9 | 2022-08-24 | {reviewed_url}]\n"
        "Title: Reviewed catalog source\n\n"
        "Reviewed body contains queryanchor and supporting detail."
    )
    with session_factory.begin() as session:
        graph = _add_graph(
            session,
            allowed_sources=[
                (standard_url, "test_feed"),
                (reviewed_url, "test_feed"),
            ],
        )
        standard_signal = _add_signal(
            session,
            graph=graph,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=standard_url,
            content=standard_content,
        )
        _add_evidence_link(
            session, graph=graph, signal=standard_signal
        )
        reviewed_signal = _add_signal(
            session,
            graph=graph,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=reviewed_url,
            content=reviewed_content,
        )
        _add_reviewed_update_event(
            session,
            team_id=graph.team_id,
            thread_id=graph.thread_id,
            signal_id=reviewed_signal.id,
        )

    packet = _retriever(session_factory, snapshot_store, provider).retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query=_QUERY,
        budget=SynthesisRetrievalBudget(max_signals=1),
    )

    expected_ids = tuple(sorted((standard_signal.id, reviewed_signal.id), key=str))
    assert tuple(
        entry.signal_id for entry in packet.authorized_signal_catalog
    ) == expected_ids
    assert len(packet.authorized_signal_catalog) == 2
    assert len(packet.retrieved_signal_excerpts) == 1
    assert len(packet.retrieved_signal_excerpts) <= 1

    retrieved_ids = set(packet.retrieval_manifest.retrieved_signal_ids)
    omitted_reasons = {
        entry.signal_id: entry.reason
        for entry in packet.retrieval_manifest.omitted_signals
    }
    catalog_by_id = {
        entry.signal_id: entry for entry in packet.authorized_signal_catalog
    }
    expected_metadata = {
        standard_signal.id: (
            standard_url,
            standard_content,
            "evidence_link",
            "Standard source header queryanchor.",
        ),
        reviewed_signal.id: (
            reviewed_url,
            reviewed_content,
            "reviewed_update_thread",
            f"[M9 | 2022-08-24 | {reviewed_url}] | Title: Reviewed catalog source",
        ),
    }
    for signal_id, signal in (
        (standard_signal.id, standard_signal),
        (reviewed_signal.id, reviewed_signal),
    ):
        entry = catalog_by_id[signal_id]
        origin_url, full_text, authorization_source, header = expected_metadata[
            signal_id
        ]
        assert entry.origin_url == origin_url == signal.origin_url
        assert entry.source_type == signal.source_type == "test_feed"
        assert entry.fetched_at == signal.fetched_at
        assert entry.content_hash == signal.content_hash
        assert entry.authorization_source == authorization_source
        assert entry.full_text_chars == len(full_text)
        assert entry.snapshot_header == header
        assert entry.retrieved is (signal_id in retrieved_ids)
        assert entry.omission_reason == (
            None if signal_id in retrieved_ids else omitted_reasons[signal_id]
        )

    serialized_catalog = packet.to_dict()["authorized_signal_catalog"]
    assert serialized_catalog == [
        entry.to_dict() for entry in packet.authorized_signal_catalog
    ]

    manifest = packet.retrieval_manifest
    manifest_basis = {
        "authorized_signal_ids": [
            str(value) for value in manifest.authorized_signal_ids
        ],
        "retrieved_signal_ids": [
            str(value) for value in manifest.retrieved_signal_ids
        ],
        "omitted_signals": [
            value.to_dict() for value in manifest.omitted_signals
        ],
        "total_excerpt_chars": manifest.total_excerpt_chars,
        "max_signals": manifest.max_signals,
        "max_total_excerpt_chars": manifest.max_total_excerpt_chars,
        "max_chars_per_signal": manifest.max_chars_per_signal,
        "embedding_space_key": manifest.embedding_space_key,
        "team_id": str(packet.team_id),
        "thread_id": str(packet.thread_id),
        "team_world_memory_revision": packet.team_world_memory_revision,
        "query": packet.query,
        "excerpt_pins": [
            {
                "signal_id": str(value.signal_id),
                "content_hash": value.content_hash,
                "excerpt_start": value.excerpt_start,
                "excerpt_end": value.excerpt_end,
            }
            for value in packet.retrieved_signal_excerpts
        ],
    }
    canonical = json.dumps(
        manifest_basis,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    expected_manifest_sha256 = "sha256:" + hashlib.sha256(
        canonical.encode("utf-8")
    ).hexdigest()
    assert manifest.manifest_sha256 == expected_manifest_sha256


def test_header_id_retrieval_boost_is_bounded_and_policy_isolated(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    provider = _HeaderRankingEmbeddingProvider()
    allowed = [
        (f"https://synthesis.example/header/T{index}", "test_feed")
        for index in range(1, 9)
    ]
    unauthorized_url = "https://outside.example/header/U1"
    with session_factory.begin() as session:
        graph = _add_graph(session, allowed_sources=allowed)
        signals: dict[int, Signal] = {}
        for index, (url, _) in enumerate(allowed, start=1):
            header = (
                f"[T{index} | 2027-01-{index:02d} | {url}]\n"
                f"Title: Hubble source T{index}\n\n"
            )
            body = (
                "denseanchor shared cosmology measurements and uncertainty context. "
                if index <= 5
                else "shared cosmology measurements and uncertainty context. "
            )
            signal = _add_signal(
                session,
                graph=graph,
                snapshot_store=snapshot_store,
                provider=provider,
                origin_url=url,
                content=header + body * 8,
            )
            _add_evidence_link(session, graph=graph, signal=signal)
            signals[index] = signal

        unauthorized = _add_signal(
            session,
            graph=graph,
            snapshot_store=snapshot_store,
            provider=provider,
            origin_url=unauthorized_url,
            content=(
                f"[U1 | 2027-01-01 | {unauthorized_url}]\n"
                "Title: Outside-policy Hubble source U1\n\n"
                "denseanchor must never authorize this source."
            ),
        )
        _add_evidence_link(session, graph=graph, signal=unauthorized)

    service = _retriever(session_factory, snapshot_store, provider)
    budget = SynthesisRetrievalBudget(
        max_signals=3,
        max_total_excerpt_chars=6_000,
        max_chars_per_signal=2_000,
        min_excerpt_chars=200,
    )

    singles = service.retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query="compare T6, T7, and T8 denseanchor",
        budget=budget,
    )
    assert set(singles.retrieval_manifest.retrieved_signal_ids) == {
        signals[6].id,
        signals[7].id,
        signals[8].id,
    }
    assert set(singles.retrieval_manifest.retrieved_signal_ids).isdisjoint(
        {signals[1].id, signals[2].id, signals[3].id}
    )

    compact_range = service.retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query="compare T6-T8 denseanchor",
        budget=budget,
    )
    assert set(compact_range.retrieval_manifest.retrieved_signal_ids) == {
        signals[6].id,
        signals[7].id,
        signals[8].id,
    }

    broad_range = service.retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query="classify ALL T1-T8 denseanchor",
        budget=budget,
    )
    assert len(broad_range.retrieval_manifest.retrieved_signal_ids) == 3
    assert set(broad_range.retrieval_manifest.retrieved_signal_ids).isdisjoint(
        {signals[6].id, signals[7].id, signals[8].id}
    )
    assert set(broad_range.retrieval_manifest.retrieved_signal_ids).issubset(
        {
            signals[1].id,
            signals[2].id,
            signals[3].id,
            signals[4].id,
            signals[5].id,
        }
    )

    authorization_isolation = service.retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query="compare U1 and T6 denseanchor",
        budget=budget,
    )
    omitted = {
        item.signal_id: item.reason
        for item in authorization_isolation.retrieval_manifest.omitted_signals
    }
    assert omitted[unauthorized.id] == "policy_unauthorized"
    assert (
        unauthorized.id
        not in authorization_isolation.retrieval_manifest.retrieved_signal_ids
    )
    catalog = {
        item.signal_id: item
        for item in authorization_isolation.authorized_signal_catalog
    }
    assert catalog[unauthorized.id].snapshot_header == ""
    assert catalog[unauthorized.id].full_text_chars == 0


def test_headerless_snapshots_have_zero_lexical_drift(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    provider = _EmbeddingProvider()
    urls = [
        f"https://synthesis.example/headerless/{index}" for index in range(3)
    ]
    with session_factory.begin() as session:
        graph = _add_graph(
            session, allowed_sources=[(url, "test_feed") for url in urls]
        )
        signals: list[Signal] = []
        texts: dict[UUID, str] = {}
        for index, url in enumerate(urls):
            content = (
                f"Headerless queryanchor source {index}. "
                "Homogeneous evidence and measurement detail. " * 8
            )
            signal = _add_signal(
                session,
                graph=graph,
                snapshot_store=snapshot_store,
                provider=provider,
                origin_url=url,
                content=content,
            )
            _add_evidence_link(session, graph=graph, signal=signal)
            signals.append(signal)
            texts[signal.id] = content

    ids = [signal.id for signal in signals]
    assert _header_matched_signal_ids(
        "queryanchor T1", ids, texts, max_range_span=3
    ) == []

    service = _retriever(session_factory, snapshot_store, provider)
    baseline = service.retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query="queryanchor",
    )
    with_unmatched_reference = service.retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query="queryanchor T1",
    )
    repeated = service.retrieve(
        team_id=graph.team_id,
        thread_id=graph.thread_id,
        query="queryanchor",
    )
    assert baseline.retrieval_manifest.retrieved_signal_ids == (
        with_unmatched_reference.retrieval_manifest.retrieved_signal_ids
    )
    assert [
        (item.signal_id, item.excerpt_start, item.excerpt_end, item.excerpt_text)
        for item in baseline.retrieved_signal_excerpts
    ] == [
        (item.signal_id, item.excerpt_start, item.excerpt_end, item.excerpt_text)
        for item in with_unmatched_reference.retrieved_signal_excerpts
    ]
    assert (
        baseline.retrieval_manifest.manifest_sha256
        == repeated.retrieval_manifest.manifest_sha256
    )
