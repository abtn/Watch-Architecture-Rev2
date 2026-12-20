"""Disposable-PostgreSQL Foundation Exit smoke across all three domains."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Sequence
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

import core.decay_scheduler as decay_scheduler
from core.context_assembly import TaskContextAssembler
from core.control_room import (
    create_operator_update_task,
    create_triage_signal_task,
)
from core.decay import bootstrap_decay_epoch, override_decay_clock_for_test
from core.decay_scheduler import DecayScheduleConfig, run_decay_schedule_tick
from core.dispatcher import TaskDispatcher
from core.embeddings import EmbeddingBatch, EmbeddingSpace
from core.generation import (
    CLOUDFLARE_PRICING_REVISION,
    DEFAULT_MODEL,
    INPUT_USD_PER_MILLION_TOKENS,
    OUTPUT_USD_PER_MILLION_TOKENS,
    GenerationCostQuote,
    GenerationResult,
    GenerationUsage,
)
from core.knowledge_index import (
    HybridKnowledgeRetriever,
    SignalIndexer,
    TeamExperienceIndexer,
)
from core.knowledge_use import (
    KnowledgeUseAssessmentRequest,
    KnowledgeUseAttributionService,
    KnowledgeUseValidationError,
    TaskKnowledgeReferenceRequest,
)
from core.models import (
    ConfidenceChange,
    Event,
    EvidenceLink,
    Hypothesis,
    KnowledgeUseAssessment,
    Objective,
    Outcome,
    Plan,
    PlanAction,
    Signal,
    SignalDisposition,
    Task,
    Team,
    TeamExperienceChunk,
    TeamPolicy,
    Thread,
)
from core.operator_application import (
    OperatorGrant,
    TrustedOperatorPrincipal,
)
from core.operator_approval import canonical_operator_identity
from core.plans import PlanService
from core.snapshot_store import SnapshotStore
from core.source_fetch import SourceFetchRequest, SourceFetchResult
from core.strategy import StrategyService
from core.strategy_proposer import StrategyProposer
from core.task_runtime import (
    TaskNotEligible,
    TaskRuntime,
    TerminalObservation,
)
from core.team_activation import (
    ActivateTeamRequest,
    StarterThreadSpec,
    TeamActivationService,
    create_activate_team_task,
)
from core.triage_creation import TriageSignalTaskRequest, current_triage_matching_pins
from core.world_memory import (
    ConfidenceChangeProposal,
    EvidenceLinkProposal,
    HypothesisCreateProposal,
    OperatorUpdateRequest,
    WorldMemoryCommitService,
    build_request_event_payload,
    task_id_for_request,
)
from tests.test_team_experience import TeamExperienceEnv

pytestmark = pytest.mark.isolated_db

_SPACE = EmbeddingSpace(
    provider="openai_compatible",
    model="text-embedding-bge-m3",
    revision=(
        "metadata-sha256:"
        "e8ffcf172118d67251eccbf45916e407b7e0537deef08f70bbd62e86518e9c69"
    ),
    dimensions=1024,
    configuration=(
        '{"adapter":"openai-embeddings-v1",'
        '"base_url":"http://192.168.1.51:1234/v1",'
        '"request_contract":"openai-compatible-embeddings-v1"}'
    ),
)
_TASK_BUDGET = {
    "max_tool_calls": 0,
    "max_cost_usd": 0.0,
    "deadline_seconds": 60,
}
_STRATEGY_TASK_BUDGET = {
    "max_tool_calls": 0,
    "max_cost_usd": 0.05,
    "deadline_seconds": 60,
}
_SOURCE_TYPE = "rss"


class DeterministicEmbeddingProvider:
    """CI-only vectors in the exact frozen D4b embedding space."""

    def current_space(self) -> EmbeddingSpace:
        return _SPACE

    def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        vectors = []
        for value in texts:
            normalized = value.casefold()
            vector = [0.0] * _SPACE.dimensions
            if "quantum astronomy" in normalized or "cross-domain marker" in normalized:
                vector[1] = 1.0
            else:
                vector[0] = 1.0
            vectors.append(tuple(vector))
        return EmbeddingBatch(space=_SPACE, vectors=tuple(vectors))


class DeterministicStrategyGenerationProvider:
    def __init__(self, content: dict[str, Any], request_id: str) -> None:
        self._content = content
        self._request_id = request_id

    def maximum_request_cost(
        self, *, system_prompt: str, user_prompt: str
    ) -> GenerationCostQuote:
        return GenerationCostQuote(
            provider="cloudflare_workers_ai",
            model=DEFAULT_MODEL,
            maximum_input_tokens=(
                len(system_prompt.encode("utf-8"))
                + len(user_prompt.encode("utf-8"))
                + 128
            ),
            maximum_output_tokens=64,
            input_usd_per_million_tokens=INPUT_USD_PER_MILLION_TOKENS,
            output_usd_per_million_tokens=OUTPUT_USD_PER_MILLION_TOKENS,
            pricing_revision=CLOUDFLARE_PRICING_REVISION,
        )

    def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
    ) -> GenerationResult:
        return GenerationResult(
            content=self._content,
            model=DEFAULT_MODEL,
            usage=GenerationUsage(
                input_tokens=24,
                output_tokens=32,
                estimated_cost_usd=Decimal("0.00001"),
            ),
            elapsed_seconds=0.01,
            request_id=self._request_id,
        )


class DeterministicFetcher:
    def __init__(self, content_by_url: dict[str, bytes]) -> None:
        self._content_by_url = content_by_url
        self.calls: list[str] = []

    def fetch(self, request: SourceFetchRequest) -> SourceFetchResult:
        self.calls.append(request.origin_url)
        return SourceFetchResult(
            origin_url=request.origin_url,
            source_type=request.source_type,
            fetched_at=datetime.now(timezone.utc),
            content=self._content_by_url[request.origin_url],
        )


def _principal(team_id: UUID, action: str, subject: str) -> TrustedOperatorPrincipal:
    return TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject=subject,
        grants=frozenset({OperatorGrant(team_id=team_id, action=action)}),
    )


def _activate_team(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    team_id: UUID,
    domain: str,
) -> tuple[UUID, ...]:
    created = create_activate_team_task(
        session_factory,
        principal=_principal(team_id, "activate_team", f"activate-{domain}"),
        request=ActivateTeamRequest(
            team_id=team_id,
            idempotency_key=f"foundation-exit-{domain}",
            starter_threads=(
                StarterThreadSpec(f"{domain} evidence review"),
                StarterThreadSpec(f"{domain} open questions"),
            ),
        ),
    )
    runtime = TaskRuntime(session_factory, snapshot_store)
    admission = runtime.admit(created.task_id)
    committed = TeamActivationService(session_factory).commit(
        created.task_id, attempt=admission.attempt_count
    )
    finalized = runtime.finalize(
        TerminalObservation(
            task_id=created.task_id,
            attempt=admission.attempt_count,
            result_category="success_team_activated",
            observed_at=committed.committed_at,
        )
    )
    assert finalized.status == "done"
    with session_factory() as session:
        team = session.get(Team, team_id)
        assert team is not None
        assert team.status == "active"
        assert team.world_memory_revision == 1
        threads = list(
            session.scalars(select(Thread).where(Thread.team_id == team_id))
        )
    assert len(threads) == 2
    assert {thread.id for thread in threads} == set(committed.starter_thread_ids)
    return committed.starter_thread_ids


def _seed_ingest_plan(
    session_factory: sessionmaker[Session],
    team_id: UUID,
    objective_id: UUID,
    action_urls: dict[str, str],
) -> dict[str, UUID]:
    plan_id, owner_task_id = uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    action_ids = {name: uuid4() for name in action_urls}
    task_ids = {name: uuid4() for name in action_urls}
    with session_factory.begin() as session:
        session.add(
            Task(
                id=owner_task_id,
                team_id=team_id,
                objective_id=objective_id,
                task_type="create_plan",
                status="running",
                attempt_count=1,
                policy_version=1,
                allowed_writes=["Plan"],
                budget=dict(_TASK_BUDGET),
            )
        )
        session.flush()
        accepted_event = Event(
            id=uuid4(),
            task_id=owner_task_id,
            type="plan_created",
            payload={"schema_version": 1},
            created_at=now,
        )
        session.add(accepted_event)
        session.flush()
        session.add(
            Plan(
                id=plan_id,
                team_id=team_id,
                objective_id=objective_id,
                created_by_task_id=owner_task_id,
                accepted_event_id=accepted_event.id,
                proposal_hash=f"foundation-exit-{plan_id}",
                assessment_basis={},
                assessment_created_at=now.isoformat(),
                budget={},
                completion_condition="configured_source_ingested",
            )
        )
        session.flush()
        for name, origin_url in action_urls.items():
            action_id = action_ids[name]
            session.add(
                PlanAction(
                    plan_id=plan_id,
                    action_id=action_id,
                    action={
                        "id": str(action_id),
                        "purpose": f"Fetch {name}.",
                        "prerequisites": [],
                        "task_type": "ingest_source",
                        "origin_url": origin_url,
                        "source_type": _SOURCE_TYPE,
                        "tools": [],
                    },
                )
            )
            session.flush()
            session.add(
                Task(
                    id=task_ids[name],
                    team_id=team_id,
                    objective_id=objective_id,
                    plan_id=plan_id,
                    plan_action_id=action_id,
                    task_type="ingest_source",
                    status="pending",
                    attempt_count=0,
                    policy_version=1,
                    allowed_writes=["Signal"],
                    budget=dict(_TASK_BUDGET),
                    max_attempts=3,
                )
            )
    return {"plan_id": plan_id, **task_ids}


def _create_strategy_task(
    session_factory: sessionmaker[Session],
    team_id: UUID,
    policy_version: int,
    statement: str,
) -> tuple[UUID, UUID]:
    objective_id, task_id = uuid4(), uuid4()
    with session_factory.begin() as session:
        session.add(
            Objective(
                id=objective_id,
                team_id=team_id,
                statement=statement,
                status="active",
            )
        )
        session.flush()
        session.add(
            Task(
                id=task_id,
                team_id=team_id,
                objective_id=objective_id,
                task_type="propose_strategy",
                status="pending",
                attempt_count=0,
                policy_version=policy_version,
                allowed_writes=[],
                budget=dict(_STRATEGY_TASK_BUDGET),
                max_attempts=3,
            )
        )
    return objective_id, task_id


def _operator_update(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    team_id: UUID,
    thread_id: UUID,
    request: OperatorUpdateRequest,
    operator_id: str,
) -> tuple[UUID, Any]:
    task_id = task_id_for_request(team_id, request.idempotency_key)
    payload = build_request_event_payload(
        task_id=task_id,
        team_id=team_id,
        policy_version=1,
        operator_id=operator_id,
        request=request,
    )
    with session_factory.begin() as session:
        inserted_id = create_operator_update_task(
            session,
            task_id=task_id,
            team_id=team_id,
            policy_version=1,
            event_payload=payload,
        )
    assert inserted_id == task_id
    runtime = TaskRuntime(session_factory, snapshot_store)
    admission = runtime.admit(task_id)
    committed = WorldMemoryCommitService(
        session_factory, snapshot_store
    ).commit(task_id, admission.attempt_count, operator_id)
    assert committed.status == "committed"
    finalized = runtime.finalize(
        TerminalObservation(
            task_id=task_id,
            attempt=admission.attempt_count,
            result_category="success_operator_update_committed",
            observed_at=committed.committed_at,
        )
    )
    assert finalized.status == "done"
    return task_id, committed


def _triage(
    session_factory: sessionmaker[Session],
    dispatcher: TaskDispatcher,
    team_id: UUID,
    signal_id: UUID,
) -> SignalDisposition:
    with session_factory.begin() as session:
        created = create_triage_signal_task(
            session,
            principal=_principal(team_id, "triage_signal", "foundation-exit-triage"),
            request=TriageSignalTaskRequest(signal_id=signal_id),
            matching_pins=None,
        )
    assert created.task_id is not None
    assert dispatcher.find_eligible_task() == created.task_id
    result = dispatcher.dispatch(created.task_id)
    assert result.status == "done"
    with session_factory() as session:
        disposition = session.scalar(
            select(SignalDisposition).where(
                SignalDisposition.team_id == team_id,
                SignalDisposition.signal_id == signal_id,
            )
        )
    assert disposition is not None
    return disposition


def _strategy_proposal(objective_id: UUID, source_url: str) -> dict[str, Any]:
    return {
        "objective_id": str(objective_id),
        "approach": "gather_configured_source",
        "reason": "Gather configured evidence relevant to this Objective.",
        "visions": [
            {
                "id": str(uuid4()),
                "name": "Evidence gathering",
                "scope": "Collect evidence from the configured source.",
                "boundary": "Do not fetch or mutate anything during proposal.",
                "workstreams": [
                    {
                        "id": str(uuid4()),
                        "name": "Configured source",
                        "purpose": "Prepare one authorized ingestion action.",
                        "actions": [
                            {
                                "id": str(uuid4()),
                                "purpose": "Ingest the configured source.",
                                "prerequisites": [],
                                "task_type": "ingest_source",
                                "origin_url": source_url,
                                "source_type": _SOURCE_TYPE,
                                "tools": [],
                            }
                        ],
                    }
                ],
            }
        ],
        "constraints": {"max_tasks": 1, "max_cost_usd": 0.0},
        "stop_conditions": ["configured_source_ingested"],
    }


def _selected_experience_entry(context: Any, item_id: UUID) -> dict[str, Any]:
    entries = [
        dict(entry)
        for entry in context.manifest["selected"]
        if entry.get("logical_core") == "team_experience"
        and entry.get("knowledge_item_id") == str(item_id)
    ]
    assert entries, "the Team's accepted KnowledgeItem must be selected into Context"
    entries[0]["context_event_id"] = str(context.event_id)
    return entries[0]


def _reference_request(
    team_id: UUID,
    task_id: UUID,
    item_id: UUID,
    entry: dict[str, Any],
    claim_id: str,
) -> TaskKnowledgeReferenceRequest:
    return TaskKnowledgeReferenceRequest(
        task_id=task_id,
        team_id=team_id,
        context_event_id=UUID(entry["context_event_id"]),
        claim_id=claim_id,
        claim_text_hash="sha256:" + "a" * 64,
        knowledge_item_id=item_id,
        knowledge_item_version=entry["knowledge_item_version"],
        knowledge_item_content_hash=entry["knowledge_item_content_hash"],
        content_hash_scheme=entry["content_hash_scheme"],
        origin_learning_change_id=UUID(entry["origin_learning_change_id"]),
        current_learning_change_id=UUID(entry["current_learning_change_id"]),
        chunk_id=UUID(entry["chunk_id"]),
        chunk_hash=entry["chunk_hash"],
    )


def test_foundation_exit_three_domain_integrated_flow(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert current_triage_matching_pins().embedding_space_key == _SPACE.key

    domains = ("newsroom", "devteam", "generalist")
    envs = {
        domain: TeamExperienceEnv(session_factory, snapshot_store)
        for domain in domains
    }
    starter_thread_ids: dict[str, tuple[UUID, ...]] = {}
    for domain, env in envs.items():
        env.create()
        with session_factory.begin() as session:
            team = session.get(Team, env.team_id)
            policy = session.scalar(
                select(TeamPolicy).where(TeamPolicy.team_id == env.team_id)
            )
            assert team is not None and policy is not None
            team.domain = domain
            team.status = "configuring"
            policy.rules = {
                "sources": [],
                "decay": {"decay_window_seconds": 60},
                "review": {"knowledge_item_interval_days": 30},
            }
        starter_thread_ids[domain] = _activate_team(
            session_factory, snapshot_store, env.team_id, domain
        )
    with session_factory() as session:
        active_teams = list(
            session.scalars(
                select(Team).where(
                    Team.id.in_([env.team_id for env in envs.values()])
                )
            )
        )
    assert {team.domain for team in active_teams} == set(domains)
    assert all(team.status == "active" for team in active_teams)

    newsroom_urls = {
        "s1": "https://news.example.test/foundation/s1",
        "s1_refetch": "https://news.example.test/foundation/s1",
        "s2": "https://news.example.test/foundation/s2",
        "s2_dup": "https://news.example.test/foundation/s2-duplicate",
        "s3": "https://news.example.test/foundation/s3",
        "cross": "https://news.example.test/foundation/cross-team",
    }
    devteam_urls = {
        "dev": "https://dev.example.test/foundation/dev",
        "cross": "https://dev.example.test/foundation/cross-team",
    }
    generalist_urls = {
        "general": "https://general.example.test/foundation/general",
    }
    action_urls = {
        "newsroom": newsroom_urls,
        "devteam": devteam_urls,
        "generalist": generalist_urls,
    }
    plan_data: dict[str, dict[str, UUID]] = {}
    for domain, env in envs.items():
        urls = action_urls[domain]
        with session_factory.begin() as session:
            policy = session.scalar(
                select(TeamPolicy).where(TeamPolicy.team_id == env.team_id)
            )
            assert policy is not None
            policy.rules = {
                **policy.rules,
                "sources": [
                    {"origin_url": url, "source_type": _SOURCE_TYPE}
                    for url in sorted(set(urls.values()))
                ],
            }
        objective_id = uuid4()
        with session_factory.begin() as session:
            session.add(
                Objective(
                    id=objective_id,
                    team_id=env.team_id,
                    statement=f"Gather configured {domain} source evidence.",
                    status="active",
                )
            )
        plan_data[domain] = _seed_ingest_plan(
            session_factory, env.team_id, objective_id, urls
        )
        plan_data[domain]["objective_id"] = objective_id

    s1_bytes = (
        b"Market report: supply increased by 5 percent in the latest quarter. "
        b"The newsroom will compare this observation with independent sources."
    )
    s2_bytes = (
        b"Market report: supply increased by 5 percent in the latest quarter. "
        b"Independent reporting confirms the same direction of change."
    )
    s3_bytes = (
        b"Quantum astronomy describes distant pulsars and unrelated stellar spectra."
    )
    cross_team_bytes = (
        b"Cross-domain marker: shared operational bulletin for separate teams."
    )
    dev_bytes = (
        b"Development bulletin describes a versioned deployment and test result."
    )
    general_bytes = (
        b"Generalist bulletin describes a coordinated operational process."
    )
    fetch_content = {
        newsroom_urls["s1"]: s1_bytes,
        newsroom_urls["s2"]: s2_bytes,
        newsroom_urls["s2_dup"]: s2_bytes,
        newsroom_urls["s3"]: s3_bytes,
        newsroom_urls["cross"]: cross_team_bytes,
        devteam_urls["dev"]: dev_bytes,
        devteam_urls["cross"]: cross_team_bytes,
        generalist_urls["general"]: general_bytes,
    }
    fetcher = DeterministicFetcher(fetch_content)
    provider = DeterministicEmbeddingProvider()
    dispatcher = TaskDispatcher(
        session_factory,
        snapshot_store,
        fetcher,
        triage_expected_embedding_space_key=_SPACE.key,
    )

    ingestion_results: dict[str, dict[str, UUID]] = {}
    for domain, env in envs.items():
        ingestion_results[domain] = {}
        for name, task_id in plan_data[domain].items():
            if name in {"plan_id", "objective_id"}:
                continue
            result = dispatcher.dispatch(task_id)
            assert result.status == "done"
            assert result.signal_id is not None
            ingestion_results[domain][name] = result.signal_id
            if domain == "newsroom" and name == "s1_refetch":
                assert result.result_category == "success_no_change"
            else:
                assert result.result_category == "success_signal_created"

    assert (
        ingestion_results["newsroom"]["s1"]
        == ingestion_results["newsroom"]["s1_refetch"]
    )
    assert (
        ingestion_results["newsroom"]["s2"]
        != ingestion_results["newsroom"]["s2_dup"]
    )
    assert fetcher.calls.count(newsroom_urls["s1"]) == 2

    indexer = SignalIndexer(session_factory, snapshot_store, provider)
    for domain, signals in ingestion_results.items():
        for signal_id in set(signals.values()):
            indexed = indexer.index_signal(signal_id)
            assert indexed.outcome == "indexed"
            assert indexed.embedding_space_key == _SPACE.key

    experience_item_ids: dict[str, UUID] = {}
    for domain, env in envs.items():
        item_id = env.add_accepted_item(
            title=f"{domain} alpha practice for source review",
            statement=f"Apply the {domain} alpha checklist before accepting evidence.",
            body="Preserve contrary evidence and compare independent observations.",
        )
        experience_item_ids[domain] = item_id
        indexed = TeamExperienceIndexer(
            session_factory, provider
        ).index_knowledge_item(item_id)
        assert indexed.outcome == "indexed"
        with session_factory() as session:
            chunks = list(
                session.scalars(
                    select(TeamExperienceChunk).where(
                        TeamExperienceChunk.knowledge_item_id == item_id
                    )
                )
            )
        assert chunks

    newsroom_team_id = envs["newsroom"].team_id
    thread_one = starter_thread_ids["newsroom"][0]
    operator_id = canonical_operator_identity(
        "https://host.example/identity", "foundation-exit-operator"
    )
    s1_id = ingestion_results["newsroom"]["s1"]
    with session_factory() as session:
        s1 = session.get(Signal, s1_id)
        assert s1 is not None
        s1_snapshot_ref = s1.snapshot_ref
        s1_content_hash = s1.content_hash

    hypothesis_id = uuid4()
    quote = "supply increased by 5 percent"
    quote_start = s1_bytes.decode("utf-8").index(quote)
    create_request = OperatorUpdateRequest(
        thread_id=thread_one,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="create-h1",
                hypothesis_id=hypothesis_id,
                statement="Supply increased during the latest quarter.",
            ),
            EvidenceLinkProposal(
                kind="evidence_link_add",
                key="cite-s1",
                hypothesis_id=hypothesis_id,
                source_kind="signal",
                signal_id=s1_id,
                snapshot_ref=s1_snapshot_ref,
                snapshot_hash=s1_content_hash,
                stance="supports",
                quote_text=quote,
                quote_start=quote_start,
                quote_end=quote_start + len(quote),
            ),
        ],
    )
    _operator_update(
        session_factory,
        snapshot_store,
        newsroom_team_id,
        thread_one,
        create_request,
        operator_id,
    )
    with session_factory() as session:
        evidence = session.scalar(
            select(EvidenceLink).where(
                EvidenceLink.team_id == newsroom_team_id,
                EvidenceLink.hypothesis_id == hypothesis_id,
            )
        )
        assert evidence is not None
        evidence_id = evidence.id

    confidence_request = OperatorUpdateRequest(
        thread_id=thread_one,
        idempotency_key=uuid4(),
        proposals=[
            ConfidenceChangeProposal(
                kind="confidence_change",
                key="raise-h1-confidence",
                hypothesis_id=hypothesis_id,
                evidence_link_id=evidence_id,
                to_confidence="high",
            )
        ],
    )
    _operator_update(
        session_factory,
        snapshot_store,
        newsroom_team_id,
        thread_one,
        confidence_request,
        operator_id,
    )
    with session_factory() as session:
        hypothesis = session.get(Hypothesis, hypothesis_id)
        team = session.get(Team, newsroom_team_id)
        assert hypothesis is not None and hypothesis.confidence == "high"
        assert team is not None
        revision_before_decay = team.world_memory_revision

    triage_outcomes = {
        "s2": _triage(
            session_factory,
            dispatcher,
            newsroom_team_id,
            ingestion_results["newsroom"]["s2"],
        ),
        "s2_dup": _triage(
            session_factory,
            dispatcher,
            newsroom_team_id,
            ingestion_results["newsroom"]["s2_dup"],
        ),
        "s3": _triage(
            session_factory,
            dispatcher,
            newsroom_team_id,
            ingestion_results["newsroom"]["s3"],
        ),
    }
    assert triage_outcomes["s2"].disposition == "matched"
    assert triage_outcomes["s2"].thread_id == thread_one
    assert triage_outcomes["s2_dup"].disposition == "duplicate"
    assert (
        triage_outcomes["s2_dup"].duplicate_of_signal_id
        == ingestion_results["newsroom"]["s2"]
    )
    assert triage_outcomes["s3"].disposition == "deferred"
    with session_factory() as session:
        assert session.scalar(
            select(Thread.id).where(
                Thread.team_id == newsroom_team_id,
                Thread.id.not_in(starter_thread_ids["newsroom"]),
            )
        ) is None

    cross_newsroom = _triage(
        session_factory,
        dispatcher,
        newsroom_team_id,
        ingestion_results["newsroom"]["cross"],
    )
    cross_devteam = _triage(
        session_factory,
        dispatcher,
        envs["devteam"].team_id,
        ingestion_results["devteam"]["cross"],
    )
    assert cross_newsroom.disposition != "duplicate"
    assert cross_devteam.disposition != "duplicate"
    assert (
        cross_newsroom.duplicate_of_signal_id
        != ingestion_results["devteam"]["cross"]
    )
    assert (
        cross_devteam.duplicate_of_signal_id
        != ingestion_results["newsroom"]["cross"]
    )

    baseline_at = datetime.now(timezone.utc)
    with override_decay_clock_for_test(baseline_at):
        with session_factory.begin() as session:
            bootstrap_decay_epoch(
                session,
                principal=_principal(
                    newsroom_team_id, "bootstrap_decay_epoch", "foundation-exit-decay"
                ),
                team_id=newsroom_team_id,
            )
    decay_as_of = baseline_at + timedelta(seconds=119)
    monkeypatch.setattr(
        decay_scheduler, "_read_database_clock", lambda _factory: decay_as_of
    )
    with override_decay_clock_for_test(decay_as_of):
        decay_report = run_decay_schedule_tick(
            session_factory,
            snapshot_store,
            DecayScheduleConfig(
                cadence_seconds=60,
                max_teams=1,
                team_ids=(newsroom_team_id,),
            ),
            {
                newsroom_team_id: _principal(
                    newsroom_team_id, "apply_decay", "foundation-exit-decay"
                )
            },
        )
    decay_team = next(
        item for item in decay_report.team_results if item.team_id == newsroom_team_id
    )
    assert decay_team.outcome == "created"
    assert decay_team.task_id is not None
    assert dispatcher.find_eligible_task() == decay_team.task_id
    with override_decay_clock_for_test(decay_as_of):
        decay_dispatch = dispatcher.dispatch(decay_team.task_id)
    assert decay_dispatch.status == "done"
    assert decay_dispatch.result_category == "success_decay_applied"
    with session_factory() as session:
        hypothesis = session.get(Hypothesis, hypothesis_id)
        decay_change = session.scalar(
            select(ConfidenceChange).where(
                ConfidenceChange.team_id == newsroom_team_id,
                ConfidenceChange.hypothesis_id == hypothesis_id,
                ConfidenceChange.cause_kind == "decay",
            )
        )
        team = session.get(Team, newsroom_team_id)
        assert hypothesis is not None and hypothesis.confidence == "moderate"
        assert decay_change is not None
        assert team is not None
        newsroom_revision = team.world_memory_revision
        assert newsroom_revision == revision_before_decay + 1

    contexts: dict[str, Any] = {}
    strategy_task_ids: dict[str, UUID] = {}
    strategy_outcomes: dict[str, UUID] = {}
    assembler = TaskContextAssembler(
        session_factory,
        snapshot_store,
        HybridKnowledgeRetriever(session_factory, snapshot_store, provider),
    )
    for domain, env in envs.items():
        objective_id, task_id = _create_strategy_task(
            session_factory,
            env.team_id,
            env.policy_version,
            f"Apply the {domain} alpha practice for source review.",
        )
        admission = TaskRuntime(session_factory, snapshot_store).admit(task_id)
        assert admission.attempt_count == 1
        context = assembler.assemble(task_id)
        contexts[domain] = context
        strategy_task_ids[domain] = task_id
        assert context.document["knowledge"]["domain_knowledge"]
        assert context.document["knowledge"]["team_experience"]
        with session_factory() as session:
            team = session.get(Team, env.team_id)
            assert team is not None
            expected_revision = team.world_memory_revision
        world_memory = context.document["world_memory"]
        assert world_memory["team_world_memory_revision"] == expected_revision
        assert {
            thread["id"] for thread in world_memory["threads"]
        } == {str(value) for value in starter_thread_ids[domain]}
        assert all(thread["status"] == "active" for thread in world_memory["threads"])

        if domain == "newsroom":
            original_bytes = snapshot_store.read(context.snapshot_ref)
            with session_factory.begin() as session:
                session.add(
                    Thread(
                        id=uuid4(),
                        team_id=env.team_id,
                        domain="newsroom",
                        title="A later update outside the assembled Context",
                        status="active",
                        created_at=datetime.now(timezone.utc),
                        last_updated_at=datetime.now(timezone.utc),
                    )
                )
                team = session.get(Team, env.team_id)
                assert team is not None
                team.world_memory_revision += 1
            replayed = assembler.assemble(task_id)
            assert replayed.replayed
            assert replayed.snapshot_ref == context.snapshot_ref
            assert snapshot_store.read(replayed.snapshot_ref) == original_bytes
            assert replayed.document == context.document

        proposal = _strategy_proposal(
            objective_id, next(iter(action_urls[domain].values()))
        )
        strategy_result = StrategyProposer(
            session_factory,
            assembler,
            DeterministicStrategyGenerationProvider(proposal, str(task_id)),
            StrategyService(session_factory),
        ).propose(task_id)
        assert strategy_result.disposition.accepted
        assert strategy_result.context.snapshot_ref == context.snapshot_ref
        finalized = TaskRuntime(session_factory, snapshot_store).finalize(
            TerminalObservation(
                task_id=task_id,
                attempt=admission.attempt_count,
                result_category="success_strategy_accepted",
                observed_at=datetime.now(timezone.utc),
                strategy_event_id=strategy_result.disposition.event_id,
            )
        )
        assert finalized.status == "done"
        with session_factory() as session:
            task = session.get(Task, task_id)
            outcome = session.get(Outcome, finalized.outcome_id)
            assert task is not None and task.status == "done"
            assert outcome is not None
            assert outcome.recorded_by_task_id == task_id
            assert outcome.outcome_type == "task_execution"
        strategy_outcomes[domain] = finalized.outcome_id

    newsroom_context = contexts["newsroom"]
    newsroom_world = newsroom_context.document["world_memory"]
    assert newsroom_world["team_world_memory_revision"] == newsroom_revision
    newsroom_hypotheses = [
        hypothesis
        for thread in newsroom_world["threads"]
        for hypothesis in thread["hypotheses"]
        if hypothesis["id"] == str(hypothesis_id)
    ]
    assert len(newsroom_hypotheses) == 1
    assert newsroom_hypotheses[0]["confidence"] == "moderate"
    assert any(
        link["quote_text"] == quote and link["signal_id"] == str(s1_id)
        for link in newsroom_hypotheses[0]["evidence_links"]
    )

    foreign_thread_ids = {
        str(thread_id)
        for domain in domains
        for thread_id in starter_thread_ids[domain]
    }
    foreign_item_ids = {str(item_id) for item_id in experience_item_ids.values()}
    foreign_signal_ids = {
        str(signal_id)
        for signals in ingestion_results.values()
        for signal_id in signals.values()
    }
    for domain, context in contexts.items():
        own_threads = {
            thread["id"] for thread in context.document["world_memory"]["threads"]
        }
        other_threads = foreign_thread_ids - {
            str(value) for value in starter_thread_ids[domain]
        }
        assert own_threads.isdisjoint(other_threads)
        own_items = {
            entry["knowledge_item_id"]
            for entry in context.document["knowledge"]["team_experience"]
        }
        other_items = foreign_item_ids - {str(experience_item_ids[domain])}
        assert own_items.isdisjoint(other_items)
        own_signals = {
            entry["signal_id"]
            for entry in context.document["knowledge"]["domain_knowledge"]
        }
        other_signals = foreign_signal_ids - {
            str(value) for value in ingestion_results[domain].values()
        }
        assert own_signals.isdisjoint(other_signals)

    attribution = KnowledgeUseAttributionService(session_factory, snapshot_store)
    references: dict[str, Any] = {}
    selected_entries: dict[str, dict[str, Any]] = {}
    for domain, env in envs.items():
        entry = _selected_experience_entry(
            contexts[domain], experience_item_ids[domain]
        )
        selected_entries[domain] = entry
        references[domain] = attribution.record_task_knowledge_reference(
            _reference_request(
                env.team_id,
                strategy_task_ids[domain],
                experience_item_ids[domain],
                entry,
                f"foundation-{domain}-claim",
            )
        )

    newsroom_entry = selected_entries["newsroom"]
    newsroom_reference = references["newsroom"]
    newsroom_assessment = attribution.record_knowledge_use_assessment(
        KnowledgeUseAssessmentRequest(
            task_knowledge_reference_id=newsroom_reference.reference_id,
            outcome_id=strategy_outcomes["newsroom"],
            team_id=newsroom_team_id,
            assessor_id="foundation-exit-operator",
            idempotency_key="foundation-newsroom-applied",
            use_classification="qualifying_applied",
            rationale="The accepted practice informed the completed strategy task.",
            evidence_notes={"basis": "selected Team Experience passage"},
            task_id=strategy_task_ids["newsroom"],
            context_event_id=UUID(newsroom_entry["context_event_id"]),
            context_snapshot_ref=newsroom_context.snapshot_ref,
            context_content_hash=newsroom_context.content_hash,
        )
    )
    assert newsroom_assessment.use_classification == "qualifying_applied"
    with session_factory() as session:
        assessment = session.get(
            KnowledgeUseAssessment, newsroom_assessment.assessment_id
        )
        assert assessment is not None
        assert assessment.task_id == strategy_task_ids["newsroom"]
        assert assessment.outcome_id == strategy_outcomes["newsroom"]
        assert assessment.context_snapshot_ref == newsroom_context.snapshot_ref

    foreign_entry = dict(selected_entries["devteam"])
    foreign_entry["context_event_id"] = str(newsroom_context.event_id)
    with pytest.raises(KnowledgeUseValidationError):
        attribution.record_task_knowledge_reference(
            _reference_request(
                newsroom_team_id,
                strategy_task_ids["newsroom"],
                experience_item_ids["devteam"],
                foreign_entry,
                "foreign-team-item-claim",
            )
        )
    with pytest.raises(KnowledgeUseValidationError):
        attribution.record_knowledge_use_assessment(
            KnowledgeUseAssessmentRequest(
                task_knowledge_reference_id=references["devteam"].reference_id,
                outcome_id=strategy_outcomes["newsroom"],
                team_id=newsroom_team_id,
                assessor_id="foundation-exit-operator",
                idempotency_key="foreign-team-reference",
                use_classification="qualifying_applied",
                rationale="A foreign Team reference must be rejected.",
                evidence_notes={},
            )
        )

    blocked_url = "https://general.example.test/foundation/blocked"
    blocked_task_id, blocked_action_id = uuid4(), uuid4()
    generalist_team_id = envs["generalist"].team_id
    with session_factory.begin() as session:
        policy = session.scalar(
            select(TeamPolicy).where(TeamPolicy.team_id == generalist_team_id)
        )
        assert policy is not None
        policy.rules = {
            **policy.rules,
            "sources": [
                *policy.rules["sources"],
                {"origin_url": blocked_url, "source_type": _SOURCE_TYPE},
            ],
        }
        session.add(
            PlanAction(
                plan_id=plan_data["generalist"]["plan_id"],
                action_id=blocked_action_id,
                action={
                    "id": str(blocked_action_id),
                    "purpose": "Remain pending after the Plan is stopped.",
                    "prerequisites": [],
                    "task_type": "ingest_source",
                    "origin_url": blocked_url,
                    "source_type": _SOURCE_TYPE,
                    "tools": [],
                },
            )
        )
        session.flush()
        session.add(
            Task(
                id=blocked_task_id,
                team_id=generalist_team_id,
                objective_id=plan_data["generalist"]["objective_id"],
                plan_id=plan_data["generalist"]["plan_id"],
                plan_action_id=blocked_action_id,
                task_type="ingest_source",
                status="pending",
                attempt_count=0,
                policy_version=1,
                allowed_writes=["Signal"],
                budget=dict(_TASK_BUDGET),
                max_attempts=3,
            )
        )
    transition_task_id = uuid4()
    with session_factory.begin() as session:
        session.add(
            Task(
                id=transition_task_id,
                team_id=generalist_team_id,
                task_type="transition_plan",
                status="running",
                attempt_count=1,
                policy_version=1,
                allowed_writes=["Plan"],
                budget=dict(_TASK_BUDGET),
            )
        )
    PlanService(session_factory).transition(
        transition_task_id,
        plan_data["generalist"]["plan_id"],
        "active",
        "stopped",
        "abandoned",
    )
    with pytest.raises(TaskNotEligible, match="plan_not_active"):
        TaskRuntime(session_factory, snapshot_store).admit(blocked_task_id)
    with session_factory() as session:
        blocked = session.get(Task, blocked_task_id)
        stopped_plan = session.get(Plan, plan_data["generalist"]["plan_id"])
        assert blocked is not None and blocked.status == "pending"
        assert blocked.attempt_count == 0
        assert stopped_plan is not None and stopped_plan.status == "stopped"
        remaining_teams = list(
            session.scalars(
                select(Team).where(
                    Team.id.in_([env.team_id for env in envs.values()])
                )
            )
        )
        assert all(team.status == "active" for team in remaining_teams)
