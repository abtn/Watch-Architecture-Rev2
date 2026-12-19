"""PostgreSQL proofs for bounded decision-structured world-memory Context."""

from __future__ import annotations

import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from core.context_assembly import (
    WORLD_MEMORY_MAX_EVIDENCE_LINKS,
    WORLD_MEMORY_MAX_HYPOTHESES,
    WORLD_MEMORY_MAX_SOURCE_SNAPSHOTS,
    WORLD_MEMORY_MAX_TEXT_CHARACTERS,
    WORLD_MEMORY_MAX_THREADS,
    WORLD_MEMORY_REPRESENTATION,
    TaskContextAssembler,
    TaskContextError,
)
from core.control_room import create_apply_decay_task
from core.decay import bootstrap_decay_epoch, override_decay_clock_for_test
from core.decay_identity import (
    ScheduleSlotDecayTaskRequest,
    format_decay_timestamp,
)
from core.knowledge_index import (
    CHUNKING_VERSION,
    HybridKnowledgeRetriever,
    TeamExperienceIndexer,
    chunk_source_text,
    text_hash,
)
from core.models import (
    Event,
    EvidenceLink,
    Hypothesis,
    KnowledgeChunk,
    Outcome,
    Signal,
    Task,
    Team,
    TeamPolicy,
    Thread,
)
from core.operator_application import OperatorGrant, TrustedOperatorPrincipal
from core.snapshot_store import SnapshotIntegrityError
from core.state_assessment import StateAssessmentBuilder
from core.strategy import StrategyService
from core.strategy_proposer import (
    MAX_STRATEGY_CONTEXT_CHARACTERS,
    StrategyProposer,
)
from core.task_runtime import TaskRuntime
from tests.test_strategy_proposer import _FakeGenerationProvider, _valid_proposal
from tests.test_team_experience import FakeEmbeddingProvider
from tests.test_team_experience import experience_env as exp_fixture  # noqa: F401

pytestmark = pytest.mark.isolated_db


@pytest.fixture
def world_env(request: pytest.FixtureRequest) -> Any:
    experience_env = request.getfixturevalue("exp_fixture")
    # The isolated_db fixture drops this database after the engine is disposed.
    experience_env.cleanup = lambda: None
    return experience_env


@dataclass(frozen=True)
class _WorldRows:
    task_id: UUID
    thread_id: UUID
    hypothesis_id: UUID
    signal_id: UUID
    snapshot_ref: str
    snapshot_hash: str
    link_ids: tuple[UUID, ...]


def _seed_world(
    env: Any,
    *,
    source_bytes: bytes = b"Signal evidence supports the alpha hypothesis.",
    source_kind: str = "signal",
    stance: str = "supports",
    quote_text: str | None = None,
    quote_start: int | None = None,
    statement: str = "The alpha mechanism is supported by the observation.",
    confidence: str = "high",
    store_snapshot: bool = True,
) -> _WorldRows:
    task_id = env.add_strategy_task("Assess the current alpha evidence.")
    thread_id, hypothesis_id, signal_id, link_id = (uuid4() for _ in range(4))
    now = datetime.now(timezone.utc).replace(microsecond=0)
    if store_snapshot:
        snapshot_ref, snapshot_hash = env.snapshot_store.put(source_bytes)
    else:
        snapshot_hash = "sha256:" + hashlib.sha256(source_bytes).hexdigest()
        snapshot_ref = f"snap://sha256/{snapshot_hash.removeprefix('sha256:')}"
    quote_end = (
        quote_start + len(quote_text)
        if quote_text is not None and quote_start is not None
        else None
    )
    with env.session_factory.begin() as session:
        session.add(
            Thread(
                id=thread_id,
                team_id=env.team_id,
                domain="science",
                title="Alpha mechanism",
                status="active",
                created_at=now,
                last_updated_at=now,
            )
        )
        session.flush()
        session.add(
            Hypothesis(
                id=hypothesis_id,
                team_id=env.team_id,
                thread_id=thread_id,
                statement=statement,
                status="active",
                confidence=confidence,
                created_at=now,
                last_touched_at=now,
            )
        )
        session.add(
            Signal(
                id=signal_id,
                domain="science",
                source_type="world_memory_fixture",
                origin_url=f"https://example.test/world-memory/{signal_id}",
                fetched_at=now,
                content_hash=snapshot_hash,
                snapshot_ref=snapshot_ref,
            )
        )
        session.flush()
        outcome_id: UUID | None = None
        if source_kind == "outcome":
            outcome_id = uuid4()
            session.add(
                Outcome(
                    id=outcome_id,
                    team_id=env.team_id,
                    subject_kind="signal",
                    subject_id=signal_id,
                    outcome_type="experiment_observation",
                    expected=None,
                    observation_snapshot_ref=snapshot_ref,
                    observation_hash=snapshot_hash,
                    observed_at=now,
                    recorded_by_task_id=task_id,
                )
            )
            session.flush()
        session.add(
            EvidenceLink(
                id=link_id,
                team_id=env.team_id,
                subject_kind="hypothesis",
                evaluation_id=None,
                hypothesis_id=hypothesis_id,
                originating_task_id=task_id,
                source_kind=source_kind,
                outcome_id=outcome_id,
                signal_id=signal_id if source_kind == "signal" else None,
                snapshot_ref=snapshot_ref,
                snapshot_hash=snapshot_hash,
                stance=stance,
                quote_text=quote_text,
                quote_start=quote_start,
                quote_end=quote_end,
                reference_key=f"rw4-4-{link_id}",
                created_at=now,
                team_revision=0,
                epoch_id=None,
                accepted_at=None,
            )
        )
    return _WorldRows(
        task_id=task_id,
        thread_id=thread_id,
        hypothesis_id=hypothesis_id,
        signal_id=signal_id,
        snapshot_ref=snapshot_ref,
        snapshot_hash=snapshot_hash,
        link_ids=(link_id,),
    )



def _override_loaded_evidence_link(
    monkeypatch: pytest.MonkeyPatch,
    link_id: UUID,
    **values: object,
) -> None:
    original_scalars = Session.scalars

    def overridden_scalars(self, statement, *args, **kwargs):
        result = original_scalars(self, statement, *args, **kwargs)
        if "evidence_links" not in str(statement).lower():
            return result
        links = list(result)
        for link in links:
            if link.id == link_id:
                for name, value in values.items():
                    set_committed_value(link, name, value)
        return links

    monkeypatch.setattr(Session, "scalars", overridden_scalars)


def _assembler(env: Any, retriever: Any | None = None) -> TaskContextAssembler:
    class _EmptyRetriever:
        def retrieve(self, team_id: UUID, query: str) -> tuple[Any, ...]:
            return ()

    return TaskContextAssembler(
        env.session_factory,
        env.snapshot_store,
        retriever if retriever is not None else _EmptyRetriever(),
    )


def test_structured_world_memory_coexists_with_both_knowledge_cores(
    world_env: Any,
) -> None:
    env = world_env
    rows = _seed_world(env, quote_text="supports", quote_start=16)
    provider = FakeEmbeddingProvider()
    item_id = env.add_accepted_item(
        title="Alpha practice",
        statement="Compare observations before accepting an explanation.",
        body="Preserve contrary evidence during source review.",
    )
    assert TeamExperienceIndexer(env.session_factory, provider).index_knowledge_item(
        item_id
    ).outcome == "indexed"

    domain_text = b"Alpha mechanism evidence from a configured source."
    domain_ref, domain_hash = env.snapshot_store.put(domain_text)
    domain_url = "https://example.test/rw4-4-domain-source"
    domain_type = "world_memory_fixture"
    chunks = chunk_source_text(domain_text)
    space = provider.current_space()
    batch = provider.embed(chunks)
    with env.session_factory.begin() as session:
        policy = session.get(TeamPolicy, env.policy_id)
        assert policy is not None
        policy.rules = {
            **policy.rules,
            "sources": [{"origin_url": domain_url, "source_type": domain_type}],
            "decay": {"decay_window_seconds": 60},
        }
        domain_signal_id = uuid4()
        session.add(
            Signal(
                id=domain_signal_id,
                domain="science",
                source_type=domain_type,
                origin_url=domain_url,
                fetched_at=datetime.now(timezone.utc),
                content_hash=domain_hash,
                snapshot_ref=domain_ref,
            )
        )
        session.flush()
        for index, chunk in enumerate(chunks):
            session.add(
                KnowledgeChunk(
                    id=uuid4(),
                    signal_id=domain_signal_id,
                    chunk_index=index,
                    chunk_text=chunk,
                    chunk_hash=text_hash(chunk),
                    source_snapshot_ref=domain_ref,
                    source_content_hash=domain_hash,
                    chunking_version=CHUNKING_VERSION,
                    embedding=list(batch.vectors[index]),
                    embedding_provider=space.provider,
                    embedding_model=space.model,
                    embedding_revision=space.revision,
                    embedding_configuration=space.configuration,
                    embedding_dimensions=space.dimensions,
                    embedding_space_key=space.key,
                )
            )
        session.add(
            Thread(
                id=uuid4(),
                team_id=env.team_id,
                domain="science",
                title="An empty but active thread",
                status="active",
                created_at=datetime.now(timezone.utc) + timedelta(seconds=1),
                last_updated_at=datetime.now(timezone.utc) + timedelta(seconds=1),
            )
        )
        # Add two more links: an Outcome-backed challenge and an unquoted mention.
        source = session.get(Signal, rows.signal_id)
        assert source is not None
        second_bytes = b"An independent outcome challenges the alpha mechanism."
        second_ref, second_hash = env.snapshot_store.put(second_bytes)
        extra_link_time = (
            datetime.now(timezone.utc).replace(microsecond=0)
            + timedelta(seconds=1)
        )
        outcome_id = uuid4()
        session.add(
            Outcome(
                id=outcome_id,
                team_id=env.team_id,
                subject_kind="signal",
                subject_id=source.id,
                outcome_type="experiment_observation",
                observation_snapshot_ref=second_ref,
                observation_hash=second_hash,
                observed_at=datetime.now(timezone.utc),
                recorded_by_task_id=rows.task_id,
            )
        )
        session.flush()
        link_sources = (
            (
                "outcome",
                "challenges",
                second_ref,
                second_hash,
                None,
                outcome_id,
                "challenges",
            ),
            (
                "signal",
                "mentions",
                rows.snapshot_ref,
                rows.snapshot_hash,
                rows.signal_id,
                None,
                None,
            ),
        )
        for (
            source_kind,
            stance,
            source_ref,
            source_hash,
            signal_id,
            outcome_ref,
            quote,
        ) in link_sources:
            link_id = uuid4()
            quote_start = (
                second_bytes.decode("utf-8").index(quote)
                if quote is not None
                else None
            )
            session.add(
                EvidenceLink(
                    id=link_id,
                    team_id=env.team_id,
                    subject_kind="hypothesis",
                    evaluation_id=None,
                    hypothesis_id=rows.hypothesis_id,
                    originating_task_id=rows.task_id,
                    source_kind=source_kind,
                    outcome_id=outcome_ref,
                    signal_id=signal_id,
                    snapshot_ref=source_ref,
                    snapshot_hash=source_hash,
                    stance=stance,
                    quote_text=quote,
                    quote_start=quote_start,
                    quote_end=(
                        quote_start + len(quote)
                        if quote is not None and quote_start is not None
                        else None
                    ),
                    reference_key=f"rw4-4-extra-{link_id}",
                    created_at=(
                        extra_link_time
                        if source_kind == "outcome"
                        else extra_link_time + timedelta(seconds=1)
                    ),
                    team_revision=0,
                    epoch_id=None,
                    accepted_at=None,
                )
            )

    retriever = HybridKnowledgeRetriever(
        env.session_factory, env.snapshot_store, provider
    )
    assessment_before = StateAssessmentBuilder(env.session_factory).build(
        env.objective_ids[-1],
        created_at=datetime.now(timezone.utc),
    )
    assembled = _assembler(env, retriever).assemble(rows.task_id)
    world_memory = assembled.document["world_memory"]
    world_manifest = assembled.manifest["world_memory"]
    assert world_memory["representation"] == WORLD_MEMORY_REPRESENTATION
    assert world_memory["team_world_memory_revision"] == 0
    assert len(world_memory["threads"]) == 2
    assert world_memory["threads"][0]["hypotheses"][0]["evidence_links"]
    assert world_memory["threads"][1]["hypotheses"] == []
    evidence_links = world_memory["threads"][0]["hypotheses"][0][
        "evidence_links"
    ]
    assert [link["stance"] for link in evidence_links] == [
        "supports",
        "challenges",
        "mentions",
    ]
    assert assembled.document["knowledge"]["domain_knowledge"]
    assert assembled.document["knowledge"]["team_experience"]
    assert world_manifest["counts"]["threads"] == 2
    assert world_manifest["counts"]["hypotheses"] == 1
    assert world_manifest["counts"]["evidence_links"] == 3
    assert world_manifest["counts"]["source_snapshots"] == 2
    expected_snapshot_hashes = {
        link["snapshot_ref"]: link["snapshot_hash"] for link in evidence_links
    }
    assert world_manifest["source_snapshot_refs"] == sorted(expected_snapshot_hashes)
    assert world_manifest["source_snapshot_hashes"] == expected_snapshot_hashes
    assert world_manifest["thread_ids"] == [
        thread["id"] for thread in world_memory["threads"]
    ]
    assert world_manifest["evidence_link_ids"] == [
        link["id"]
        for thread in world_memory["threads"]
        for hypothesis in thread["hypotheses"]
        for link in hypothesis["evidence_links"]
    ]
    from core.knowledge_index import content_hash
    from core.state_assessment import _canonical_json

    assert world_manifest["world_memory_hash"] == content_hash(
        _canonical_json(world_memory).encode("utf-8")
    )
    assert assessment_before.basis.sha256 == assembled.assessment.basis.sha256

    proposal_fixture = SimpleNamespace(
        objective_id=assembled.assessment.objective.id,
        source_url=domain_url,
        source_type=domain_type,
    )
    generation_provider = _FakeGenerationProvider(_valid_proposal(proposal_fixture))
    proposer = StrategyProposer(
        env.session_factory,
        _assembler(env, retriever),
        generation_provider,
        StrategyService(env.session_factory),
    )
    result = proposer.propose(rows.task_id)
    assert result.disposition.accepted
    assert len(generation_provider.calls[0][1]) <= MAX_STRATEGY_CONTEXT_CHARACTERS


def test_excluded_world_memory_rows_do_not_consume_bounds_or_validate_stale_links(
    world_env: Any,
) -> None:
    env = world_env
    rows = _seed_world(env)
    now = datetime.now(timezone.utc)
    stale_ref = "snap://sha256/" + "f" * 64
    stale_hash = "sha256:" + "f" * 64
    with env.session_factory.begin() as session:
        session.add_all(
            [
                Thread(
                    id=uuid4(),
                    team_id=env.team_id,
                    domain="other-domain",
                    title="Other domain",
                    status="active",
                    created_at=now,
                    last_updated_at=now,
                ),
                Thread(
                    id=uuid4(),
                    team_id=env.team_id,
                    domain="science",
                    title="Dormant",
                    status="dormant",
                    created_at=now,
                    last_updated_at=now,
                ),
                Thread(
                    id=uuid4(),
                    team_id=env.team_id,
                    domain="science",
                    title="Resolved",
                    status="resolved",
                    created_at=now,
                    last_updated_at=now,
                ),
            ]
        )
        for index, status in enumerate(("superseded", "rejected")):
            thread_id = rows.thread_id
            hypothesis_id = uuid4()
            session.add(
                Hypothesis(
                    id=hypothesis_id,
                    team_id=env.team_id,
                    thread_id=thread_id,
                    statement="X" * (WORLD_MEMORY_MAX_TEXT_CHARACTERS + 1),
                    status=status,
                    confidence="high",
                    created_at=now,
                    last_touched_at=now,
                )
            )
            session.flush()
            stale_id = uuid4()
            session.add(
                EvidenceLink(
                    id=stale_id,
                    team_id=env.team_id,
                    subject_kind="hypothesis",
                    evaluation_id=None,
                    hypothesis_id=hypothesis_id,
                    originating_task_id=rows.task_id,
                    source_kind="signal",
                    outcome_id=None,
                    signal_id=rows.signal_id,
                    snapshot_ref=stale_ref,
                    snapshot_hash=stale_hash,
                    stance="supports",
                    quote_text=None,
                    quote_start=None,
                    quote_end=None,
                    reference_key=f"rw4-4-excluded-stale-{index}-{stale_id}",
                    created_at=now,
                )
            )
        other_team_id, other_policy_id, other_task_id = uuid4(), uuid4(), uuid4()
        other_thread_id = uuid4()
        other_hypothesis_id = uuid4()
        session.add(Team(id=other_team_id, domain="science", status="active"))
        session.flush()
        session.add(
            TeamPolicy(
                id=other_policy_id,
                team_id=other_team_id,
                version=1,
                rules={"sources": []},
            )
        )
        session.flush()
        session.add(
            Task(
                id=other_task_id,
                team_id=other_team_id,
                task_type="operator_update",
                status="done",
                policy_version=1,
                allowed_writes=[],
                budget={"max_tool_calls": 0, "max_cost_usd": 0.0},
                max_attempts=3,
            )
        )
        session.add(
            Thread(
                id=other_thread_id,
                team_id=other_team_id,
                domain="science",
                title="Cross-Team thread",
                status="active",
                created_at=now,
                last_updated_at=now,
            )
        )
        session.flush()
        session.add(
            Hypothesis(
                id=other_hypothesis_id,
                team_id=other_team_id,
                thread_id=other_thread_id,
                statement="Cross-Team hypothesis",
                status="active",
                confidence="low",
                created_at=now,
                last_touched_at=now,
            )
        )
        session.flush()
        session.add(
            EvidenceLink(
                id=uuid4(),
                team_id=other_team_id,
                subject_kind="hypothesis",
                evaluation_id=None,
                hypothesis_id=other_hypothesis_id,
                originating_task_id=other_task_id,
                source_kind="signal",
                outcome_id=None,
                signal_id=rows.signal_id,
                snapshot_ref=rows.snapshot_ref,
                snapshot_hash=rows.snapshot_hash,
                stance="supports",
                quote_text=None,
                quote_start=None,
                quote_end=None,
                reference_key=f"rw4-4-cross-team-{uuid4()}",
                created_at=now,
            )
        )

    assembled = _assembler(env).assemble(rows.task_id)
    world = assembled.document["world_memory"]
    assert [thread["id"] for thread in world["threads"]] == [str(rows.thread_id)]
    assert [hypothesis["id"] for hypothesis in world["threads"][0]["hypotheses"]] == [
        str(rows.hypothesis_id)
    ]


@pytest.mark.parametrize(
    ("mutation", "reason"),
    [
        ("wrong_signal_domain", "world_memory_signal_team_mismatch"),
        ("stale_reference", "world_memory_evidence_snapshot_stale"),
        ("stale_hash", "world_memory_evidence_snapshot_stale"),
        ("missing_snapshot", "world_memory_source_snapshot_integrity_failure"),
        ("snapshot_read_failure", "world_memory_source_snapshot_integrity_failure"),
        ("snapshot_hash_mismatch", "world_memory_source_snapshot_hash_mismatch"),
        ("non_utf8", "world_memory_source_snapshot_not_utf8"),
        ("quote_mismatch", "world_memory_evidence_quote_mismatch"),
    ],
)
def test_world_memory_rejects_invalid_signal_provenance(
    world_env: Any,
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
    reason: str,
) -> None:
    env = world_env
    source = b"Signal evidence supports alpha."
    rows = _seed_world(
        env,
        source_bytes=b"\xff" if mutation == "non_utf8" else source,
        quote_text="wrong" if mutation == "quote_mismatch" else None,
        quote_start=0 if mutation == "quote_mismatch" else None,
        store_snapshot=mutation != "missing_snapshot",
    )
    if mutation == "wrong_signal_domain":
        original_get = Session.get

        def wrong_signal_domain(self, entity, ident, *args, **kwargs):
            value = original_get(self, entity, ident, *args, **kwargs)
            if entity is Signal and value is not None:
                set_committed_value(value, "domain", "medicine")
            return value

        monkeypatch.setattr(Session, "get", wrong_signal_domain)
    elif mutation == "stale_reference":
        stale_digest = "e" * 64
        _override_loaded_evidence_link(
            monkeypatch,
            rows.link_ids[0],
            snapshot_ref=f"snap://sha256/{stale_digest}",
        )
    elif mutation == "stale_hash":
        _override_loaded_evidence_link(
            monkeypatch,
            rows.link_ids[0],
            snapshot_hash=f"sha256:{'d' * 64}",
        )
    if mutation == "snapshot_read_failure":
        monkeypatch.setattr(
            env.snapshot_store,
            "read",
            lambda _reference: (_ for _ in ()).throw(
                SnapshotIntegrityError("missing")
            ),
        )
    elif mutation == "snapshot_hash_mismatch":
        monkeypatch.setattr(env.snapshot_store, "read", lambda _reference: b"tampered")
    with pytest.raises(TaskContextError, match=reason):
        _assembler(env).assemble(rows.task_id)




def test_world_memory_rejects_invalid_quote_shape(
    world_env: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = world_env
    rows = _seed_world(env, quote_text="Signal", quote_start=0)
    _override_loaded_evidence_link(
        monkeypatch, rows.link_ids[0], quote_start=None
    )
    with pytest.raises(
        TaskContextError, match="world_memory_evidence_quote_shape_invalid"
    ):
        _assembler(env).assemble(rows.task_id)


def test_outcome_with_wrong_team_is_rejected(
    world_env: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = world_env
    rows = _seed_world(env, source_kind="outcome")
    original_get = Session.get

    def wrong_team_outcome(self, entity, ident, *args, **kwargs):
        value = original_get(self, entity, ident, *args, **kwargs)
        if entity is Outcome and value is not None:
            set_committed_value(value, "team_id", uuid4())
        return value

    monkeypatch.setattr(Session, "get", wrong_team_outcome)
    with pytest.raises(TaskContextError, match="world_memory_outcome_team_mismatch"):
        _assembler(env).assemble(rows.task_id)


def test_outcome_without_observation_snapshot_fails_closed(
    world_env: Any,
) -> None:
    env = world_env
    rows = _seed_world(env)
    now = datetime.now(timezone.utc)
    outcome_id = uuid4()
    with env.session_factory.begin() as session:
        session.add(
            Outcome(
                id=outcome_id,
                team_id=env.team_id,
                subject_kind="signal",
                subject_id=rows.signal_id,
                outcome_type="prediction_registered",
                expected={"prediction": "alpha"},
                observation_snapshot_ref=None,
                observation_hash=None,
                observed_at=None,
                recorded_by_task_id=rows.task_id,
            )
        )
        session.flush()
        session.add(
            EvidenceLink(
                id=uuid4(),
                team_id=env.team_id,
                subject_kind="hypothesis",
                evaluation_id=None,
                hypothesis_id=rows.hypothesis_id,
                originating_task_id=rows.task_id,
                source_kind="outcome",
                outcome_id=outcome_id,
                signal_id=None,
                snapshot_ref=rows.snapshot_ref,
                snapshot_hash=rows.snapshot_hash,
                stance="challenges",
                quote_text=None,
                quote_start=None,
                quote_end=None,
                reference_key=f"rw4-4-outcome-missing-{uuid4()}",
                created_at=now,
                team_revision=0,
                epoch_id=None,
                accepted_at=None,
            )
        )
    with pytest.raises(
        TaskContextError, match="world_memory_outcome_team_mismatch"
    ):
        _assembler(env).assemble(rows.task_id)


@pytest.mark.parametrize(
    ("kind", "count", "reason"),
    [
        ("threads", WORLD_MEMORY_MAX_THREADS + 1, "world_memory_thread_limit_exceeded"),
        (
            "hypotheses",
            WORLD_MEMORY_MAX_HYPOTHESES + 1,
            "world_memory_hypothesis_limit_exceeded",
        ),
        (
            "links",
            WORLD_MEMORY_MAX_EVIDENCE_LINKS + 1,
            "world_memory_evidence_limit_exceeded",
        ),
        (
            "snapshots",
            WORLD_MEMORY_MAX_SOURCE_SNAPSHOTS + 1,
            "world_memory_snapshot_bound_exceeded",
        ),
        (
            "characters",
            WORLD_MEMORY_MAX_TEXT_CHARACTERS + 1,
            "world_memory_character_limit_exceeded",
        ),
    ],
)
def test_world_memory_bounds_fail_closed(
    world_env: Any,
    kind: str,
    count: int,
    reason: str,
) -> None:
    env = world_env
    initial_statement = (
        "x" * (count - len("Alpha mechanism"))
        if kind == "characters"
        else "The alpha mechanism is supported by the observation."
    )
    rows = _seed_world(env, statement=initial_statement)
    now = datetime.now(timezone.utc)
    with env.session_factory.begin() as session:
        if kind == "threads":
            for index in range(count - 1):
                session.add(
                    Thread(
                        id=uuid4(),
                        team_id=env.team_id,
                        domain="science",
                        title=f"Overflow thread {index}",
                        status="active",
                        created_at=now + timedelta(seconds=index + 1),
                        last_updated_at=now,
                    )
                )
        elif kind == "hypotheses":
            for index in range(count - 1):
                session.add(
                    Hypothesis(
                        id=uuid4(),
                        team_id=env.team_id,
                        thread_id=rows.thread_id,
                        statement=f"Overflow hypothesis {index}",
                        status="active",
                        confidence="low",
                        created_at=now + timedelta(seconds=index + 1),
                        last_touched_at=now,
                    )
                )
        elif kind == "links":
            for index in range(count - 1):
                session.add(
                    EvidenceLink(
                        id=uuid4(),
                        team_id=env.team_id,
                        subject_kind="hypothesis",
                        evaluation_id=None,
                        hypothesis_id=rows.hypothesis_id,
                        originating_task_id=rows.task_id,
                        source_kind="signal",
                        outcome_id=None,
                        signal_id=rows.signal_id,
                        snapshot_ref=rows.snapshot_ref,
                        snapshot_hash=rows.snapshot_hash,
                        stance="supports",
                        quote_text=None,
                        quote_start=None,
                        quote_end=None,
                        reference_key=f"rw4-4-overflow-{index}-{uuid4()}",
                        created_at=now + timedelta(seconds=index + 1),
                    )
                )
        elif kind == "snapshots":
            for index in range(count - 1):
                raw = f"distinct evidence snapshot {index}".encode("utf-8")
                reference, digest = env.snapshot_store.put(raw)
                signal_id, link_id = uuid4(), uuid4()
                session.add(
                    Signal(
                        id=signal_id,
                        domain="science",
                        source_type="fixture",
                        origin_url=f"https://example.test/distinct/{index}",
                        fetched_at=now,
                        content_hash=digest,
                        snapshot_ref=reference,
                    )
                )
                session.flush()
                session.add(
                    EvidenceLink(
                        id=link_id,
                        team_id=env.team_id,
                        subject_kind="hypothesis",
                        evaluation_id=None,
                        hypothesis_id=rows.hypothesis_id,
                        originating_task_id=rows.task_id,
                        source_kind="signal",
                        outcome_id=None,
                        signal_id=signal_id,
                        snapshot_ref=reference,
                        snapshot_hash=digest,
                        stance="supports",
                        quote_text=None,
                        quote_start=None,
                        quote_end=None,
                        reference_key=f"rw4-4-distinct-{index}-{link_id}",
                        created_at=now + timedelta(seconds=index + 1),
                    )
                )
    with pytest.raises(TaskContextError, match=reason):
        _assembler(env).assemble(rows.task_id)


def test_ordering_is_deterministic_and_historical_replay_ignores_later_memory_updates(
    world_env: Any,
) -> None:
    env = world_env
    rows = _seed_world(env)
    second_task = env.add_strategy_task("Compare the same world-memory state.")
    early_thread_id = uuid4()
    early_one_id, early_two_id = UUID(int=1), UUID(int=2)
    early_link_one_id, early_link_two_id = UUID(int=30), UUID(int=40)
    with env.session_factory.begin() as session:
        first_thread = session.get(Thread, rows.thread_id)
        team = session.get(Team, env.team_id)
        assert first_thread is not None and team is not None
        first_thread.created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        team.world_memory_revision += 1
        session.add(
            Thread(
                id=early_thread_id,
                team_id=env.team_id,
                domain="science",
                title="Earlier thread by timestamp",
                status="active",
                created_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
                last_updated_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
            )
        )
        for identifier, statement in (
            (early_two_id, "Earlier hypothesis two."),
            (early_one_id, "Earlier hypothesis one."),
        ):
            session.add(
                Hypothesis(
                    id=identifier,
                    team_id=env.team_id,
                    thread_id=rows.thread_id,
                    statement=statement,
                    status="active",
                    confidence="low",
                    created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
                    last_touched_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
                )
            )
        session.flush()
        for identifier, hypothesis_id in (
            (early_link_two_id, early_one_id),
            (early_link_one_id, early_one_id),
            (UUID(int=50), early_two_id),
        ):
            session.add(
                EvidenceLink(
                    id=identifier,
                    team_id=env.team_id,
                    subject_kind="hypothesis",
                    evaluation_id=None,
                    hypothesis_id=hypothesis_id,
                    originating_task_id=rows.task_id,
                    source_kind="signal",
                    outcome_id=None,
                    signal_id=rows.signal_id,
                    snapshot_ref=rows.snapshot_ref,
                    snapshot_hash=rows.snapshot_hash,
                    stance="supports",
                    quote_text=None,
                    quote_start=None,
                    quote_end=None,
                    reference_key=f"rw4-4-order-{identifier}",
                    created_at=datetime(2023, 1, 1, tzinfo=timezone.utc),
                )
            )
    assembler = _assembler(env)
    first = assembler.assemble(rows.task_id)
    second = assembler.assemble(second_task)
    assert first.document["world_memory"] == second.document["world_memory"]
    assert first.manifest["world_memory"] == second.manifest["world_memory"]
    ordered_threads = first.document["world_memory"]["threads"]
    assert ordered_threads[0]["id"] == str(early_thread_id)
    ordered_hypotheses = ordered_threads[1]["hypotheses"]
    assert [item["id"] for item in ordered_hypotheses] == [
        str(early_one_id),
        str(early_two_id),
        str(rows.hypothesis_id),
    ]
    assert [link["id"] for link in ordered_hypotheses[0]["evidence_links"]] == [
        str(early_link_one_id),
        str(early_link_two_id),
    ]
    with env.session_factory.begin() as session:
        thread = session.get(Thread, rows.thread_id)
        hypothesis = session.get(Hypothesis, rows.hypothesis_id)
        team = session.get(Team, env.team_id)
        assert thread is not None and hypothesis is not None and team is not None
        thread.status = "resolved"
        hypothesis.confidence = "moderate"
        team.world_memory_revision += 1
    replay = assembler.assemble(rows.task_id)
    assert replay.replayed is True
    assert replay.snapshot_ref == first.snapshot_ref
    assert replay.content_hash == first.content_hash
    assert replay.document == first.document
    fresh_task_id = env.add_strategy_task("Read the changed world-memory state.")
    fresh = assembler.assemble(fresh_task_id)
    assert len(fresh.document["world_memory"]["threads"]) == 1
    assert fresh.document["world_memory"]["threads"][0]["hypotheses"] == []
    assert fresh.document["world_memory"]["team_world_memory_revision"] == 2


def test_concurrent_assembly_commits_one_context_event(
    world_env: Any,
) -> None:
    env = world_env
    task_id = env.add_strategy_task("Race two context assemblers.")
    barrier = threading.Barrier(2)

    class _BarrierRetriever:
        def retrieve(self, team_id: UUID, query: str) -> tuple[Any, ...]:
            barrier.wait(timeout=20)
            return ()

    assembler = _assembler(env, _BarrierRetriever())
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(assembler.assemble, task_id) for _ in range(2)]
        left, right = (future.result(timeout=60) for future in futures)
    assert left.snapshot_ref == right.snapshot_ref
    assert left.content_hash == right.content_hash
    assert left.event_id == right.event_id
    assert sorted((left.replayed, right.replayed)) == [False, True]
    with env.session_factory() as session:
        assert session.scalar(
            select(func.count()).select_from(Event).where(
                Event.task_id == task_id,
                Event.type == "context_assembled",
            )
        ) == 1


def test_fresh_context_after_real_decay_reflects_confidence_and_team_revision(
    world_env: Any,
) -> None:
    env = world_env
    rows = _seed_world(env, confidence="high")
    with env.session_factory() as session:
        hypothesis = session.get(Hypothesis, rows.hypothesis_id)
        assert hypothesis is not None
        now = hypothesis.created_at
    principal = TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject="rw4-4-decay-test",
        grants=frozenset(
            {
                OperatorGrant(
                    team_id=env.team_id, action="bootstrap_decay_epoch"
                ),
                OperatorGrant(team_id=env.team_id, action="apply_decay"),
            }
        ),
    )
    source_task_id = uuid4()
    with env.session_factory.begin() as session:
        policy = session.get(TeamPolicy, env.policy_id)
        assert policy is not None
        policy.rules = {
            **policy.rules,
            "decay": {"decay_window_seconds": 60},
        }
        session.add(
            Task(
                id=source_task_id,
                team_id=env.team_id,
                task_type="operator_update",
                status="done",
                attempt_count=1,
                policy_version=env.policy_version,
                objective_id=None,
                plan_id=None,
                plan_action_id=None,
                allowed_writes=["Hypothesis"],
                budget={"max_tool_calls": 0, "max_cost_usd": 0.0},
                completed_at=now,
                max_attempts=3,
            )
        )
        session.flush()
        session.add(
            Event(
                id=uuid4(),
                task_id=source_task_id,
                type="hypothesis_created",
                payload={
                    "team_id": str(env.team_id),
                    "task_id": str(source_task_id),
                    "hypothesis_id": str(rows.hypothesis_id),
                    "thread_id": str(rows.thread_id),
                    "confidence": "high",
                    "accepted_at": format_decay_timestamp(now),
                },
                created_at=now,
            )
        )
    with override_decay_clock_for_test(now):
        with env.session_factory.begin() as session:
            bootstrap_decay_epoch(
                session, principal=principal, team_id=env.team_id
            )
    request = ScheduleSlotDecayTaskRequest(
        team_id=env.team_id,
        schedule_slot="nightly",
    )
    with override_decay_clock_for_test(now + timedelta(seconds=60)):
        with env.session_factory.begin() as session:
            created = create_apply_decay_task(
                session,
                principal=principal,
                request=request,
                snapshot_store=env.snapshot_store,
            )
    assert created.task_id is not None
    with override_decay_clock_for_test(now + timedelta(seconds=60)):
        result = TaskRuntime(
            env.session_factory, env.snapshot_store
        ).execute_apply_decay(created.task_id)
    assert result.status == "done"
    fresh_task_id = env.add_strategy_task("Use the decayed hypothesis state.")
    fresh = _assembler(env).assemble(fresh_task_id)
    world = fresh.document["world_memory"]
    assert world["threads"][0]["hypotheses"][0]["confidence"] == "moderate"
    assert world["team_world_memory_revision"] > 0
