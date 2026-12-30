"""Real-PostgreSQL proofs for the minimal host and CLI composition root."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator, Sequence
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

import core.host_cli as host_cli
from core.embeddings import EmbeddingBatch, EmbeddingSpace
from core.generation import GenerationCostQuote, GenerationResult, GenerationUsage
from core.generation_cost import (
    AuthorizedUpdateThreadRateCard,
    TaskGenerationCostService,
)
from core.host_cli import (
    HostConfig,
    HostConfigError,
    HostRetryPolicy,
    HostRuntimeSession,
    WatchHost,
    main,
)
from core.knowledge_index import (
    CHUNKING_VERSION,
    HybridKnowledgeRetriever,
    chunk_source_text,
    text_hash,
)
from core.models import (
    ConfidenceChange,
    Event,
    EvidenceLink,
    Hypothesis,
    KnowledgeChunk,
    Signal,
    Task,
    TaskGenerationCharge,
    Team,
    TeamPolicy,
    Thread,
)
from core.operator_application import (
    OperatorApplicationAdapter,
    OperatorGrant,
    TrustedOperatorPrincipal,
)
from core.snapshot_store import SnapshotStore
from core.synthesis_retrieval import (
    GroundedSynthesisPacket,
    GroundedSynthesisRetriever,
    SynthesisRetrievalBudget,
    SynthesisRetrievalManifest,
)
from core.task_runtime import RecoveryResult, TaskNotFinalizable, TaskRuntime
from core.update_thread import UpdateThreadTaskRequest
from core.update_thread_worker import UpdateThreadWorker, UpdateThreadWorkerError
from scripts.provision_runtime_dml import provision_runtime_dml

_RETRY_REASON = "openai_compatible_http_502"
_DATABASE_ENV = (
    "DATABASE_ADMIN_URL",
    "WATCH_MIGRATOR_PASSWORD",
    "WATCH_RUNTIME_PASSWORD",
)


@dataclass
class _HostDatabase:
    admin_engine: Any
    runtime_engine: Any
    admin_sessions: sessionmaker[Session]
    runtime_sessions: sessionmaker[Session]
    snapshot_store: SnapshotStore
    snapshot_dir: Path
    team_id: UUID
    policy_id: UUID
    runtime_url: str
    maintenance_url: str
    database_name: str


def _psycopg_url(url: object) -> str:
    return make_url(str(url)).set(drivername="postgresql").render_as_string(
        hide_password=False
    )


def _create_probe_database(
    admin_url_text: str, database_name: str
) -> tuple[str, str]:
    base = make_url(admin_url_text)
    maintenance_url = base.set(
        drivername="postgresql", database="postgres"
    ).render_as_string(hide_password=False)
    with psycopg.connect(maintenance_url, autocommit=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                sql.SQL("CREATE DATABASE {} OWNER watch_owner").format(
                    sql.Identifier(database_name)
                )
            )

    probe_admin_url = base.set(database=database_name).render_as_string(
        hide_password=False
    )
    try:
        with psycopg.connect(_psycopg_url(probe_admin_url)) as connection:
            with connection.cursor() as cursor:
                cursor.execute("CREATE EXTENSION IF NOT EXISTS vector")
                cursor.execute("ALTER SCHEMA public OWNER TO watch_owner")
                cursor.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
                cursor.execute(
                    sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(
                        sql.Identifier(database_name)
                    )
                )
                cursor.execute(
                    sql.SQL(
                        "GRANT CONNECT ON DATABASE {} "
                        "TO watch_migrator, watch_runtime"
                    ).format(sql.Identifier(database_name))
                )
                cursor.execute(
                    "GRANT USAGE ON SCHEMA public TO watch_migrator, watch_runtime"
                )
                cursor.execute(
                    "ALTER DEFAULT PRIVILEGES FOR ROLE watch_owner IN SCHEMA public "
                    "GRANT SELECT ON TABLES TO watch_runtime"
                )
                cursor.execute(
                    "ALTER DEFAULT PRIVILEGES FOR ROLE watch_owner IN SCHEMA public "
                    "GRANT SELECT ON SEQUENCES TO watch_runtime"
                )
            connection.commit()
    except Exception:
        _drop_probe_database(maintenance_url, database_name)
        raise
    return probe_admin_url, maintenance_url


def _drop_probe_database(maintenance_url: str, database_name: str) -> None:
    with psycopg.connect(maintenance_url, autocommit=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                    sql.Identifier(database_name)
                )
            )


@pytest.fixture(scope="module")
def host_database(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_HostDatabase]:
    missing = [name for name in _DATABASE_ENV if not os.environ.get(name)]
    if missing:
        pytest.skip("host CLI PostgreSQL proof requires " + ", ".join(missing))

    admin_url_text = os.environ["DATABASE_ADMIN_URL"]
    database_name = f"watch_host_cli_{uuid4().hex}"
    probe_admin_url = ""
    maintenance_url = ""
    database_created = False
    admin_engine = None
    runtime_engine = None
    prior_database_url = os.environ.get("DATABASE_URL")
    try:
        probe_admin_url, maintenance_url = _create_probe_database(
            admin_url_text, database_name
        )
        database_created = True
        probe_url = make_url(probe_admin_url)
        migration_url = probe_url.set(
            drivername="postgresql+psycopg",
            username="watch_migrator",
            password=os.environ["WATCH_MIGRATOR_PASSWORD"],
        )
        os.environ["DATABASE_URL"] = migration_url.render_as_string(
            hide_password=False
        )
        repository_root = Path(__file__).resolve().parents[1]
        command.upgrade(Config(str(repository_root / "alembic.ini")), "head")

        provision_result = provision_runtime_dml(probe_admin_url, opt_in="1")
        assert provision_result["lock_functions"] == 7
        assert provision_result["delete_tables"] == [
            "knowledge_chunks",
            "team_experience_chunks",
        ]

        admin_engine_url = probe_url.set(drivername="postgresql+psycopg")
        admin_engine = create_engine(admin_engine_url, pool_pre_ping=True)
        runtime_url = probe_url.set(
            drivername="postgresql+psycopg",
            username="watch_runtime",
            password=os.environ["WATCH_RUNTIME_PASSWORD"],
        ).render_as_string(hide_password=False)
        runtime_engine = create_engine(runtime_url, pool_pre_ping=True)
        admin_sessions = sessionmaker(
            bind=admin_engine,
            expire_on_commit=False,
        )
        runtime_sessions = sessionmaker(
            bind=runtime_engine,
            class_=HostRuntimeSession,
            expire_on_commit=False,
        )
        root = tmp_path_factory.mktemp("watch-host-cli") / database_name
        snapshot_dir = root / "snapshots"
        snapshot_dir.mkdir(parents=True)
        snapshot_store = SnapshotStore(snapshot_dir)

        team_id = uuid4()
        policy_id = uuid4()
        with admin_sessions.begin() as session:
            session.add(
                Team(
                    id=team_id,
                    domain="host-cli-test",
                    status="active",
                )
            )
            session.flush()
            session.add(
                TeamPolicy(
                    id=policy_id,
                    team_id=team_id,
                    version=1,
                    schema_version=1,
                    rules={},
                )
            )

        yield _HostDatabase(
            admin_engine=admin_engine,
            runtime_engine=runtime_engine,
            admin_sessions=admin_sessions,
            runtime_sessions=runtime_sessions,
            snapshot_store=snapshot_store,
            snapshot_dir=snapshot_dir,
            team_id=team_id,
            policy_id=policy_id,
            runtime_url=runtime_url,
            maintenance_url=maintenance_url,
            database_name=database_name,
        )
    finally:
        if prior_database_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prior_database_url
        if runtime_engine is not None:
            runtime_engine.dispose()
        if admin_engine is not None:
            admin_engine.dispose()
        if database_created and maintenance_url:
            _drop_probe_database(maintenance_url, database_name)


def _new_task(
    database: _HostDatabase,
    task_type: str = "update_thread",
    *,
    status: str = "pending",
    max_attempts: int = 3,
    max_cost_usd: float = 0.02,
    created_at: datetime | None = None,
) -> UUID:
    task_id = uuid4()
    now = created_at if created_at is not None else datetime.now(timezone.utc)
    writes = (
        ["EvidenceLink", "Hypothesis", "ConfidenceChange"]
        if task_type == "update_thread"
        else []
    )
    with database.admin_sessions.begin() as session:
        session.add(
            Task(
                id=task_id,
                team_id=database.team_id,
                task_type=task_type,
                status=status,
                attempt_count=0,
                policy_version=1,
                allowed_writes=writes,
                budget={
                    "max_tool_calls": 0,
                    "max_cost_usd": max_cost_usd,
                    "deadline_seconds": 45,
                },
                completed_at=now if status == "done" else None,
                max_attempts=max_attempts,
                created_at=now,
            )
        )
    return task_id


def _task_events(database: _HostDatabase, task_id: UUID) -> list[dict[str, Any]]:
    with database.admin_sessions() as session:
        events = list(
            session.scalars(
                select(Event)
                .where(Event.task_id == task_id)
                .order_by(Event.created_at, Event.id)
            )
        )
    return [{"type": event.type, "payload": event.payload} for event in events]


def _add_event(
    session: Session,
    task_id: UUID,
    event_type: str,
    payload: dict[str, Any],
) -> None:
    session.add(
        Event(
            id=uuid4(),
            task_id=task_id,
            type=event_type,
            payload=payload,
            created_at=datetime.now(timezone.utc),
        )
    )


def _add_charge(
    session: Session,
    task_id: UUID,
    attempt: int,
    *,
    status: str,
    failure_reason: str | None,
) -> None:
    now = datetime.now(timezone.utc)
    reconciled = status == "reconciled"
    session.add(
        TaskGenerationCharge(
            id=uuid4(),
            task_id=task_id,
            attempt_count=attempt,
            operation="update_thread",
            provider="openai_compatible",
            model="watch-host-cli-fake",
            pricing_revision="watch-host-cli-test-v1",
            max_input_tokens=100,
            max_output_tokens=32,
            input_usd_per_million_tokens=Decimal("1"),
            output_usd_per_million_tokens=Decimal("1"),
            reserved_cost_usd=Decimal("0.000132"),
            accounted_cost_usd=(
                Decimal("0.000090") if reconciled else None
            ),
            input_tokens=80 if reconciled else None,
            output_tokens=10 if reconciled else None,
            request_id=f"host-cli-attempt-{attempt}" if reconciled else None,
            status=status,
            failure_reason=failure_reason,
            created_at=now,
            settled_at=now,
        )
    )


class _FakeUpdateThreadWorker:
    """Write deterministic durable outcomes while Host reads through watch_runtime."""

    def __init__(
        self,
        admin_sessions: sessionmaker[Session],
        behaviors: dict[UUID, str] | None = None,
    ) -> None:
        self._admin_sessions = admin_sessions
        self.behaviors = behaviors or {}
        self.runs: dict[UUID, int] = {}
        self.provider_calls: dict[UUID, int] = {}

    def run(self, task_id: UUID) -> SimpleNamespace:
        run_number = self.runs.get(task_id, 0) + 1
        self.runs[task_id] = run_number
        behavior = self.behaviors.get(task_id, "done")
        is_budget_exhaustion_attempt = False
        if behavior == "budget" and run_number == 2:
            with self._admin_sessions() as session:
                task = session.get(Task, task_id)
                assert task is not None
                prior_charges = list(
                    session.scalars(
                        select(TaskGenerationCharge).where(
                            TaskGenerationCharge.task_id == task_id
                        )
                    )
                )
                already_accounted = sum(
                    (
                        charge.accounted_cost_usd
                        if charge.accounted_cost_usd is not None
                        else charge.reserved_cost_usd
                        for charge in prior_charges
                    ),
                    start=Decimal("0"),
                )
                maximum_task_cost = Decimal(
                    str(task.budget.get("max_cost_usd", "0"))
                )
                is_budget_exhaustion_attempt = (
                    already_accounted + Decimal("0.000132")
                    > maximum_task_cost
                )
        if not is_budget_exhaustion_attempt:
            self.provider_calls[task_id] = self.provider_calls.get(task_id, 0) + 1

        with self._admin_sessions.begin() as session:
            task = session.get(Task, task_id)
            assert task is not None
            task.attempt_count += 1
            attempt = task.attempt_count
            task.status = "running"
            now = datetime.now(timezone.utc)
            if (
                behavior in {"transient", "budget"} and run_number == 1
            ) or (behavior == "transient_twice" and run_number <= 2):
                payload = {
                    "from_status": "running",
                    "to_status": "pending",
                    "attempt_count": attempt,
                    "result_category": "retryable_failure",
                    "failure_reason": _RETRY_REASON,
                }
                task.status = "pending"
                _add_event(session, task_id, "task_attempt_failed", payload)
                _add_event(session, task_id, "task_retry_scheduled", payload)
                _add_charge(
                    session,
                    task_id,
                    attempt,
                    status="unknown",
                    failure_reason=_RETRY_REASON,
                )
                raise_after_commit = UpdateThreadWorkerError(_RETRY_REASON)
            elif behavior == "budget" and is_budget_exhaustion_attempt:
                reason = "task_generation_budget_exhausted"
                payload = {
                    "from_status": "running",
                    "to_status": "failed",
                    "attempt_count": attempt,
                    "result_category": "terminal_failure",
                    "failure_reason": reason,
                }
                task.status = "failed"
                task.completed_at = None
                _add_event(session, task_id, "task_attempt_failed", payload)
                _add_event(session, task_id, "task_failed", payload)
                raise_after_commit = UpdateThreadWorkerError(reason)
            elif behavior == "model_output_retry" and run_number == 1:
                reason = "update_thread_model_output_invalid"
                payload = {
                    "from_status": "running",
                    "to_status": "pending",
                    "attempt_count": attempt,
                    "result_category": "retryable_failure",
                    "failure_reason": reason,
                }
                task.status = "pending"
                _add_event(session, task_id, "task_attempt_failed", payload)
                _add_event(session, task_id, "task_retry_scheduled", payload)
                _add_event(
                    session,
                    task_id,
                    "update_thread_output_rejected",
                    {
                        "schema_version": 1,
                        "task_id": str(task_id),
                        "attempt": attempt,
                        "reason": reason,
                        "category": "duplicate_json_object_key",
                        "proposal_index": None,
                        "proposal_key": None,
                        "detail": "key=key",
                    },
                )
                _add_charge(
                    session,
                    task_id,
                    attempt,
                    status="reconciled",
                    failure_reason=None,
                )
                raise_after_commit = UpdateThreadWorkerError(
                    reason, retryable=True
                )
            elif behavior in {
                "duplicate_json_object_key",
                "generation_truncated_length",
            }:
                reason = "update_thread_model_output_invalid"
                category = behavior
                payload = {
                    "from_status": "running",
                    "to_status": "failed",
                    "attempt_count": attempt,
                    "result_category": "terminal_failure",
                    "failure_reason": reason,
                }
                task.status = "failed"
                task.completed_at = None
                _add_event(session, task_id, "task_attempt_failed", payload)
                _add_event(session, task_id, "task_failed", payload)
                _add_event(
                    session,
                    task_id,
                    "update_thread_output_rejected",
                    {
                        "attempt": attempt,
                        "reason": reason,
                        "category": category,
                        "detail": "field=proposals",
                    },
                )
                _add_charge(
                    session,
                    task_id,
                    attempt,
                    status="reconciled",
                    failure_reason=None,
                )
                raise_after_commit = UpdateThreadWorkerError(reason)
            else:
                task.status = "done"
                task.completed_at = now
                if behavior in {"transient", "model_output_retry"}:
                    _add_charge(
                        session,
                        task_id,
                        attempt,
                        status="reconciled",
                        failure_reason=None,
                    )
                _add_event(
                    session,
                    task_id,
                    "task_completed",
                    {
                        "from_status": "running",
                        "to_status": "done",
                        "attempt_count": attempt,
                        "result_category": "success_update_thread_committed",
                        "failure_reason": None,
                    },
                )
                raise_after_commit = None

        if raise_after_commit is not None:
            raise raise_after_commit
        return SimpleNamespace(attempt=attempt)


class _OpenAICompatibleEmptyProvider:
    provider_name = "openai_compatible"
    model = "watch-host-cli-empty-proposals"
    pricing_revision = "watch-host-cli-empty-proposals-v1"

    def __init__(self) -> None:
        self.calls = 0

    def maximum_request_cost(
        self, *, system_prompt: str, user_prompt: str
    ) -> GenerationCostQuote:
        input_tokens = (
            len(system_prompt.encode("utf-8"))
            + len(user_prompt.encode("utf-8"))
            + 128
        )
        return GenerationCostQuote(
            provider=self.provider_name,
            model=self.model,
            maximum_input_tokens=input_tokens,
            maximum_output_tokens=32,
            input_usd_per_million_tokens=Decimal("0.1"),
            output_usd_per_million_tokens=Decimal("0.1"),
            pricing_revision=self.pricing_revision,
        )

    def generate_raw(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
        timeout_seconds: float | None = None,
        deadline_monotonic: float | None = None,
    ) -> GenerationResult:
        del temperature, timeout_seconds, deadline_monotonic
        self.calls += 1
        input_tokens = (
            len(system_prompt.encode("utf-8"))
            + len(user_prompt.encode("utf-8"))
            + 128
        )
        return GenerationResult(
            content={},
            model=self.model,
            usage=GenerationUsage(
                input_tokens=input_tokens,
                output_tokens=8,
                estimated_cost_usd=(
                    Decimal(input_tokens + 8) * Decimal("0.1") / Decimal(1_000_000)
                ),
            ),
            elapsed_seconds=0.001,
            request_id="host-cli-openai-empty-request",
            raw_content='{"proposals":[]}',
            finish_reason="stop",
        )


def _new_live_update_thread_task(database: _HostDatabase) -> UUID:
    source_task_id, signal_id, thread_id = (uuid4() for _ in range(3))
    content = b"Host CLI live update-thread empty-proposal fixture."
    snapshot_ref, snapshot_hash = database.snapshot_store.put(content)
    now = datetime.now(timezone.utc)
    with database.admin_sessions.begin() as session:
        session.add(
            Task(
                id=source_task_id,
                team_id=database.team_id,
                task_type="ingest_source",
                status="done",
                attempt_count=1,
                policy_version=1,
                allowed_writes=["Signal"],
                budget={
                    "max_tool_calls": 0,
                    "max_cost_usd": 0.0,
                    "deadline_seconds": 60,
                },
                completed_at=now,
            )
        )
        session.add(
            Signal(
                id=signal_id,
                domain="host-cli-test",
                source_type="fixture",
                origin_url=f"https://example.test/{signal_id}",
                fetched_at=now,
                content_hash=snapshot_hash,
                snapshot_ref=snapshot_ref,
            )
        )
        session.add(
            Thread(
                id=thread_id,
                team_id=database.team_id,
                domain="host-cli-test",
                title="Host CLI no-change fixture",
                status="active",
            )
        )
    principal = TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject="host-cli-update-thread",
        grants=frozenset(
            {OperatorGrant(database.team_id, "request_update_thread")}
        ),
    )
    created = OperatorApplicationAdapter(
        database.admin_sessions
    ).create_update_thread_task(
        principal,
        UpdateThreadTaskRequest(
            thread_id=thread_id,
            idempotency_key=uuid4(),
        ),
    )
    return created.task_id


def _live_update_thread_worker(
    database: _HostDatabase,
) -> tuple[UpdateThreadWorker, _OpenAICompatibleEmptyProvider]:
    provider = _OpenAICompatibleEmptyProvider()
    rate_card = AuthorizedUpdateThreadRateCard(
        provider="openai_compatible",
        model=provider.model,
        pricing_revision=provider.pricing_revision,
        input_usd_per_million_tokens=Decimal("0.1"),
        output_usd_per_million_tokens=Decimal("0.1"),
        max_output_tokens=32,
        max_context_tokens=32_768,
    )
    cost_service = TaskGenerationCostService(
        database.runtime_sessions,
        update_thread_rate_cards=(rate_card,),
    )
    worker = UpdateThreadWorker(
        database.runtime_sessions,
        database.snapshot_store,
        provider,
        cost_service=cost_service,
    )
    return worker, provider


class _FakeDispatcher:
    def __init__(self, admin_sessions: sessionmaker[Session]) -> None:
        self._admin_sessions = admin_sessions
        self.dispatch_calls: list[UUID] = []
        self.recovery_calls = 0

    def dispatch(self, task_id: UUID) -> SimpleNamespace:
        self.dispatch_calls.append(task_id)
        with self._admin_sessions.begin() as session:
            task = session.get(Task, task_id)
            assert task is not None
            task.attempt_count += 1
            task.status = "done"
            task.completed_at = datetime.now(timezone.utc)
            attempt = task.attempt_count
        return SimpleNamespace(task_id=task_id, attempt=attempt, status="done")

    def recover_interrupted(self) -> RecoveryResult:
        self.recovery_calls += 1
        return RecoveryResult(retried=(uuid4(),), failed=(), skipped=())


class _FakeRuntime:
    def __init__(self) -> None:
        self.recovery_calls = 0

    def recover_interrupted(self) -> RecoveryResult:
        self.recovery_calls += 1
        return RecoveryResult(completed=(uuid4(),), inconsistent=())


class _FakeSynthesisRetriever:
    def __init__(self, packet: GroundedSynthesisPacket) -> None:
        self.packet = packet
        self.received_budget = None
        self.received_focus_signal_ids = None

    def retrieve(self, *, team_id, thread_id, query, budget, focus_signal_ids=None):
        assert team_id == self.packet.team_id
        assert thread_id == self.packet.thread_id
        assert query == self.packet.query
        self.received_budget = budget
        self.received_focus_signal_ids = focus_signal_ids
        return self.packet


def _host(
    database: _HostDatabase,
    *,
    worker: Any | None = None,
    dispatcher: Any | None = None,
    runtime: Any | None = None,
    retriever: Any | None = None,
    sleep_fn=None,
) -> WatchHost:
    task_runtime = runtime or TaskRuntime(
        database.runtime_sessions, database.snapshot_store
    )
    return WatchHost(
        session_factory=database.runtime_sessions,
        snapshot_store=database.snapshot_store,
        task_runtime=task_runtime,
        dispatcher=dispatcher,
        update_thread_worker=worker,
        synthesis_retriever=retriever,
        sleep_fn=sleep_fn if sleep_fn is not None else __import__("time").sleep,
        snapshot_dir=database.snapshot_dir,
        engine=database.runtime_engine,
    )


def _world_memory_counts(database: _HostDatabase) -> tuple[int, int, int]:
    with database.admin_sessions() as session:
        return (
            session.query(Hypothesis).count(),
            session.query(EvidenceLink).count(),
            session.query(ConfidenceChange).count(),
        )


def test_check_env_real_watch_runtime_privilege_and_secret_scrubbing(
    host_database: _HostDatabase,
) -> None:
    host = _host(host_database)
    result = host.check_env(verify_least_privilege=True)

    assert result["ok"] is True
    assert result["current_user"] == "watch_runtime"
    assert result["rolsuper"] is False
    assert result["alembic_version"] == "0029_f1_runtime_lock_helpers"
    least_privilege = result["least_privilege"]
    assert least_privilege["passed"] is True
    assert least_privilege["denied"] == least_privilege["total"] == 6
    assert set(least_privilege["checks"].values()) == {"denied"}

    serialized = json.dumps(result, sort_keys=True)
    assert os.environ["WATCH_RUNTIME_PASSWORD"] not in serialized
    assert os.environ["WATCH_MIGRATOR_PASSWORD"] not in serialized


def test_host_config_requires_explicit_postgres_url_and_scrubs_credentials(
    host_database: _HostDatabase,
) -> None:
    with pytest.raises(HostConfigError) as missing:
        HostConfig.from_environ(
            {
                "DATABASE_URL": "postgresql://fallback.invalid/watch",
                "DATABASE_ADMIN_URL": "postgresql://admin.invalid/watch",
                "TEST_DATABASE_URL": "postgresql://test.invalid/watch",
                "WATCH_SNAPSHOT_DIR": str(host_database.snapshot_dir),
            }
        )
    assert missing.value.reason == "runtime_database_url_required"

    with pytest.raises(HostConfigError) as non_postgres:
        HostConfig.from_environ(
            {
                "WATCH_RUNTIME_DATABASE_URL": "sqlite:///tmp/watch.db",
                "WATCH_SNAPSHOT_DIR": str(host_database.snapshot_dir),
            }
        )
    assert non_postgres.value.reason == "runtime_database_url_must_be_postgresql"

    database_password = "host-config-database-password-marker"
    api_key = "host-config-api-key-marker"
    config = HostConfig.from_environ(
        {
            "WATCH_RUNTIME_DATABASE_URL": (
                "postgresql+psycopg://watch_runtime:"
                + database_password
                + "@localhost:5432/watch"
            ),
            "WATCH_SNAPSHOT_DIR": str(host_database.snapshot_dir),
            "WATCH_LLM_BASE_URL": "https://api.example.test/v1",
            "WATCH_LLM_MODEL": "test-model",
            "WATCH_LLM_API_KEY": api_key,
            "WATCH_LLM_INPUT_RATE": "1",
            "WATCH_LLM_OUTPUT_RATE": "2",
            "WATCH_LLM_PRICING_REVISION": "test-pricing-v1",
        }
    )
    safe_public_view = repr(config) + json.dumps(config.to_dict(), sort_keys=True)
    assert database_password not in safe_public_view
    assert api_key not in safe_public_view
    assert "runtime_database_url" not in config.to_dict()
    assert "llm_api_key" not in config.to_dict()




def test_host_config_requires_embedding_revision_and_ignores_empty_space_key(
    tmp_path: Path,
) -> None:
    base = {
        "WATCH_RUNTIME_DATABASE_URL": "postgresql://watch_runtime@localhost/watch",
        "WATCH_SNAPSHOT_DIR": str(tmp_path),
        "WATCH_EMBEDDING_BASE_URL": "http://embedding.example.test/v1",
        "WATCH_EMBEDDING_MODEL": "test-embedding",
    }
    with pytest.raises(HostConfigError) as missing_revision:
        HostConfig.from_environ(base)
    assert missing_revision.value.reason == "embedding_revision_required"

    config = HostConfig.from_environ(
        {
            "WATCH_RUNTIME_DATABASE_URL": "postgresql://watch_runtime@localhost/watch",
            "WATCH_SNAPSHOT_DIR": str(tmp_path),
            "WATCH_EMBEDDING_SPACE_KEY": "",
        }
    )
    assert config.embedding_base_url is None
    assert config.embedding_space_key is None
    assert config.to_dict()["embedding_configured"] is False
    assert config.enable_team_experience_playbook is True
    assert config.llm_response_format_json_object is False
    assert config.retry_invalid_model_output is False
    assert config.to_dict()["retry_invalid_model_output"] is False


@pytest.mark.parametrize(
    ("variable", "value", "expected_reason"),
    [
        (
            "WATCH_EMBEDDING_SPACE_KEY",
            "sha256:" + "A" * 64,
            "embedding_space_key_invalid",
        ),
        (
            "WATCH_ENABLE_TEAM_EXPERIENCE_PLAYBOOK",
            "yes",
            "enable_team_experience_playbook_invalid",
        ),
        (
            "WATCH_LLM_RESPONSE_FORMAT_JSON_OBJECT",
            "1",
            "llm_response_format_json_object_invalid",
        ),
        (
            "WATCH_RETRY_INVALID_MODEL_OUTPUT",
            "yes",
            "retry_invalid_model_output_invalid",
        ),
    ],
)
def test_host_config_rejects_invalid_optional_wiring_values(
    tmp_path: Path,
    variable: str,
    value: str,
    expected_reason: str,
) -> None:
    environ = {
        "WATCH_RUNTIME_DATABASE_URL": "postgresql://watch_runtime@localhost/watch",
        "WATCH_SNAPSHOT_DIR": str(tmp_path),
        "WATCH_EMBEDDING_BASE_URL": "http://embedding.example.test/v1",
        "WATCH_EMBEDDING_MODEL": "test-embedding",
        "WATCH_EMBEDDING_REVISION": "test-revision-v1",
    }
    environ[variable] = value
    with pytest.raises(HostConfigError) as invalid:
        HostConfig.from_environ(environ)
    assert invalid.value.reason == expected_reason


def _record_factory(
    calls: dict[str, Any], name: str, result: Any
):
    def factory(*args: Any, **kwargs: Any) -> Any:
        calls[name] = {"args": args, "kwargs": kwargs}
        return result

    return factory


@pytest.mark.parametrize(
    ("playbook_value", "expected_enabled"),
    [("false", False), ("TrUe", True)],
)
def test_from_config_wires_embedding_generation_and_playbook_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    playbook_value: str,
    expected_enabled: bool,
) -> None:
    embedding_space_key = "sha256:" + "a" * 64
    environ = {
        "WATCH_RUNTIME_DATABASE_URL": (
            "postgresql+psycopg://watch_runtime:config-test@localhost:5432/watch"
        ),
        "WATCH_SNAPSHOT_DIR": str(tmp_path),
        "WATCH_EMBEDDING_BASE_URL": "http://embedding.example.test/v1",
        "WATCH_EMBEDDING_MODEL": "test-embedding",
        "WATCH_EMBEDDING_REVISION": "test-revision-v1",
        "WATCH_EMBEDDING_SPACE_KEY": embedding_space_key,
        "WATCH_ENABLE_TEAM_EXPERIENCE_PLAYBOOK": playbook_value,
        "WATCH_LLM_BASE_URL": "https://llm.example.test/v1",
        "WATCH_LLM_MODEL": "test-generation",
        "WATCH_LLM_API_KEY": "test-only-key",
        "WATCH_LLM_INPUT_RATE": "1",
        "WATCH_LLM_OUTPUT_RATE": "2",
        "WATCH_LLM_PRICING_REVISION": "test-pricing-v1",
        "WATCH_LLM_RESPONSE_FORMAT_JSON_OBJECT": "TRUE",
        "WATCH_RETRY_INVALID_MODEL_OUTPUT": "true",
    }
    config = HostConfig.from_environ(environ)
    calls: dict[str, Any] = {}
    engine = SimpleNamespace(
        dispose=lambda: calls.__setitem__("engine_disposed", True)
    )
    snapshot_store = object()
    runtime = object()
    embedding_provider = object()
    hybrid_retriever = object()
    synthesis_retriever = object()
    generation_config = object()
    generation_provider = object()
    rate_card = object()
    cost_service = object()
    context_assembler = object()
    update_thread_worker = object()

    class _RateCardFactory:
        @staticmethod
        def from_config(value: object) -> object:
            calls["rate_card_config"] = value
            return rate_card

    replacements = {
        "create_engine": _record_factory(calls, "engine", engine),
        "SnapshotStore": _record_factory(calls, "snapshot_store", snapshot_store),
        "TaskRuntime": _record_factory(calls, "runtime", runtime),
        "RestrictedFetcher": _record_factory(calls, "fetcher", object()),
        "TaskDispatcher": _record_factory(calls, "dispatcher", object()),
        "OpenAICompatibleEmbeddingProvider": _record_factory(
            calls, "embedding_provider", embedding_provider
        ),
        "HybridKnowledgeRetriever": _record_factory(
            calls, "hybrid_retriever", hybrid_retriever
        ),
        "GroundedSynthesisRetriever": _record_factory(
            calls, "synthesis_retriever", synthesis_retriever
        ),
        "OpenAICompatibleGenerationConfig": _record_factory(
            calls, "generation_config", generation_config
        ),
        "OpenAICompatibleGenerationProvider": _record_factory(
            calls, "generation_provider", generation_provider
        ),
        "AuthorizedUpdateThreadRateCard": _RateCardFactory,
        "TaskGenerationCostService": _record_factory(
            calls, "cost_service", cost_service
        ),
        "UpdateThreadContextAssembler": _record_factory(
            calls, "context_assembler", context_assembler
        ),
        "UpdateThreadWorker": _record_factory(
            calls, "update_thread_worker", update_thread_worker
        ),
    }
    for name, replacement in replacements.items():
        monkeypatch.setattr(host_cli, name, replacement)

    host = WatchHost.from_config(config)
    try:
        assert calls["dispatcher"]["kwargs"][
            "triage_expected_embedding_space_key"
        ] == embedding_space_key
        assert calls["embedding_provider"]["kwargs"]["revision"] == "test-revision-v1"
        assert (
            calls["generation_config"]["kwargs"]["response_format_json_object"] is True
        )
        assert (
            calls["context_assembler"]["kwargs"]["team_experience_retriever"]
            is (hybrid_retriever if expected_enabled else None)
        )
        public_config = config.to_dict()
        assert public_config["embedding_space_key"] == embedding_space_key
        assert public_config["enable_team_experience_playbook"] is expected_enabled
        assert public_config["llm_response_format_json_object"] is True
        assert config.retry_invalid_model_output is True
        assert public_config["retry_invalid_model_output"] is True
        assert (
            calls["update_thread_worker"]["kwargs"]["retry_invalid_model_output"]
            is True
        )
    finally:
        host.close()
        assert calls["engine_disposed"] is True

def test_from_config_uses_psycopg_for_standard_postgresql_url(
    host_database: _HostDatabase,
) -> None:
    standard_url = make_url(host_database.runtime_url).set(
        drivername="postgresql"
    ).render_as_string(hide_password=False)
    config = HostConfig.from_environ(
        {
            "WATCH_RUNTIME_DATABASE_URL": standard_url,
            "WATCH_SNAPSHOT_DIR": str(host_database.snapshot_dir),
        }
    )
    host = WatchHost.from_config(config)
    try:
        report = host.check_env()
        assert report["current_user"] == "watch_runtime"
        assert report["alembic_version"] == "0029_f1_runtime_lock_helpers"
    finally:
        host.close()


def test_run_task_retries_exact_durable_retry_pair_then_reconciles_charge(
    host_database: _HostDatabase,
) -> None:
    task_id = _new_task(host_database)
    worker = _FakeUpdateThreadWorker(
        host_database.admin_sessions, {task_id: "transient"}
    )
    host = _host(host_database, worker=worker, sleep_fn=lambda _delay: None)

    result = host.run_task(task_id)

    assert result.action == "executed"
    assert result.initial_status == "pending"
    assert result.final_status == "done", {
        "record": result.to_dict(),
        "events": _task_events(host_database, task_id),
    }
    assert result.attempts_run == 2
    assert [item.outcome for item in result.attempt_history] == [
        "pending_retry_scheduled",
        "done",
    ]
    first, second = result.attempt_history
    assert first.attempt_number == 1
    assert first.retryable is True
    assert first.failure_reason == _RETRY_REASON
    assert first.charge_status == "unknown"
    assert first.charge_accounted_usd is None
    assert second.attempt_number == 2
    assert second.charge_status == "reconciled"
    assert worker.provider_calls[task_id] == 2

    replay = host.run_task(task_id)
    assert replay.action == "skipped_already_done"
    assert replay.attempts_run == 0
    assert worker.runs[task_id] == 2


def test_run_task_unknown_charge_budget_exhaustion_blocks_second_provider_call(
    host_database: _HostDatabase,
) -> None:
    task_id = _new_task(host_database, max_cost_usd=0.0002)
    worker = _FakeUpdateThreadWorker(
        host_database.admin_sessions, {task_id: "budget"}
    )
    host = _host(host_database, worker=worker, sleep_fn=lambda _delay: None)

    result = host.run_task(task_id)

    assert result.final_status == "failed", {
        "record": result.to_dict(),
        "events": _task_events(host_database, task_id),
    }
    assert result.attempts_run == 2
    assert result.attempt_history[0].charge_status == "unknown"
    assert result.attempt_history[0].retryable is True
    assert result.attempt_history[1].failure_reason == (
        "task_generation_budget_exhausted"
    )
    assert result.attempt_history[1].retryable is False
    assert worker.runs[task_id] == 2
    assert worker.provider_calls[task_id] == 1

    with host_database.admin_sessions() as session:
        charges = list(
            session.scalars(
                select(TaskGenerationCharge).where(
                    TaskGenerationCharge.task_id == task_id
                )
            )
        )
    assert len(charges) == 1
    assert charges[0].status == "unknown"
    assert charges[0].reserved_cost_usd == Decimal("0.000132")
    assert charges[0].accounted_cost_usd is None
    with host_database.admin_sessions() as session:
        task = session.get(Task, task_id)
        assert task is not None
        assert task.budget["max_cost_usd"] == 0.0002


@pytest.mark.parametrize(
    ("failure", "expected_category"),
    [
        ("duplicate_json_object_key", "duplicate_json_object_key"),
        ("generation_truncated_length", "generation_truncated_length"),
    ],
)
def test_run_task_validation_failure_is_terminal_without_world_memory_writes(
    host_database: _HostDatabase,
    failure: str,
    expected_category: str,
) -> None:
    task_id = _new_task(host_database)
    before_counts = _world_memory_counts(host_database)
    worker = _FakeUpdateThreadWorker(
        host_database.admin_sessions, {task_id: failure}
    )
    host = _host(host_database, worker=worker)

    result = host.run_task(
        task_id, retry_policy=HostRetryPolicy(max_retries_per_task=2)
    )

    assert result.final_status == "failed"
    assert result.attempts_run == 1
    assert result.attempt_history[0].retryable is False
    assert result.attempt_history[0].failure_reason == (
        "update_thread_model_output_invalid"
    )
    assert result.attempt_history[0].diagnostic_category == expected_category
    assert result.attempt_history[0].charge_status == "reconciled"
    assert worker.provider_calls[task_id] == 1
    assert _world_memory_counts(host_database) == before_counts


def test_run_task_idempotency_skips_done_and_failed_without_mutation(
    host_database: _HostDatabase,
) -> None:
    done_id = _new_task(host_database, status="done")
    failed_id = _new_task(host_database, status="failed")
    worker = _FakeUpdateThreadWorker(host_database.admin_sessions)
    host = _host(host_database, worker=worker)

    with host_database.admin_sessions() as session:
        before_events = session.query(Event).count()
        before_charges = session.query(TaskGenerationCharge).count()

    done = host.run_task(done_id)
    failed = host.run_task(failed_id)

    assert done.action == "skipped_already_done"
    assert failed.action == "skipped_terminal_failed"
    assert done.attempts_run == failed.attempts_run == 0
    assert worker.runs == {}
    with host_database.admin_sessions() as session:
        assert session.query(Event).count() == before_events
        assert session.query(TaskGenerationCharge).count() == before_charges


def test_run_pending_is_bounded_filtered_and_counts_dispatcher_tasks(
    host_database: _HostDatabase,
) -> None:
    pending_since = datetime(2000, 1, 1, tzinfo=timezone.utc)
    update_id = _new_task(
        host_database, "update_thread", created_at=pending_since
    )
    dispatch_id = _new_task(
        host_database, "apply_decay", created_at=pending_since
    )
    _new_task(host_database, "unsupported_kind")
    _new_task(host_database, "update_thread", status="done")
    _new_task(host_database, "apply_decay", status="failed")

    worker = _FakeUpdateThreadWorker(host_database.admin_sessions)
    dispatcher = _FakeDispatcher(host_database.admin_sessions)
    host = _host(host_database, worker=worker, dispatcher=dispatcher)

    report = host.run_pending(
        max_tasks=2,
        task_types=("update_thread", "apply_decay"),
    )

    assert report.scanned_count == 2
    assert report.executed_count == 2
    assert report.done_count == 2
    assert report.pending_count == 0
    assert report.failed_count == 0
    assert report.skipped_count == 0
    assert report.max_tasks == 2
    assert {record.task_id for record in report.results} == {
        update_id,
        dispatch_id,
    }
    assert report.to_dict()["scanned_count"] == 2
    assert dispatcher.dispatch_calls == [dispatch_id]


def test_recover_delegates_to_dispatcher_or_task_runtime(
    host_database: _HostDatabase,
) -> None:
    runtime = _FakeRuntime()
    dispatcher = _FakeDispatcher(host_database.admin_sessions)
    host_with_dispatcher = _host(
        host_database, runtime=runtime, dispatcher=dispatcher
    )
    dispatched = host_with_dispatcher.recover()
    assert dispatcher.recovery_calls == 1
    assert runtime.recovery_calls == 0
    assert "retried" in dispatched["recovery"]

    runtime_only = _FakeRuntime()
    host_without_dispatcher = _host(host_database, runtime=runtime_only)
    recovered = host_without_dispatcher.recover()
    assert runtime_only.recovery_calls == 1
    assert "completed" in recovered["recovery"]


def test_query_thread_delegates_budget_and_attaches_retrieval_audit_read_only(
    host_database: _HostDatabase,
) -> None:
    thread_id = uuid4()
    signal_id = uuid4()
    manifest = SynthesisRetrievalManifest(
        authorized_signal_ids=(signal_id,),
        retrieved_signal_ids=(signal_id,),
        omitted_signals=(),
        total_excerpt_chars=300,
        max_signals=2,
        max_total_excerpt_chars=1_000,
        max_chars_per_signal=400,
        embedding_space_key="sha256:" + "a" * 64,
        manifest_sha256="sha256:" + "b" * 64,
    )
    packet = GroundedSynthesisPacket(
        team_id=host_database.team_id,
        thread_id=thread_id,
        thread_title="Host CLI retrieval proof",
        thread_status="active",
        team_world_memory_revision=0,
        query="source evidence",
        hypotheses=(),
        evidence_links=(),
        confidence_changes=(),
        retrieved_signal_excerpts=(),
        retrieval_manifest=manifest,
    )
    retriever = _FakeSynthesisRetriever(packet)
    host = _host(host_database, retriever=retriever)

    with host_database.admin_sessions() as session:
        before_events = session.query(Event).count()
        before_tasks = session.query(Task).count()
        before_charges = session.query(TaskGenerationCharge).count()

    response = host.query_thread(
        team_id=host_database.team_id,
        thread_id=thread_id,
        query="source evidence",
        budget=SynthesisRetrievalBudget(
            max_signals=2,
            max_total_excerpt_chars=1_000,
            max_chars_per_signal=400,
            include_matched_dispositions=False,
        ),
        expected_relevant_signal_ids=(signal_id,),
        focus_signal_ids=(signal_id,),
    )

    assert retriever.received_budget.max_signals == 2
    assert retriever.received_budget.max_total_excerpt_chars == 1_000
    assert retriever.received_budget.include_matched_dispositions is False
    assert retriever.received_focus_signal_ids == (signal_id,)
    assert response["schema_version"] == "watch-grounded-synthesis-v1"
    assert response["retrieval_audit"]["retrieval_recall"] == 1.0
    assert response["retrieval_audit"]["retrieved_relevant_ids"] == [str(signal_id)]
    with host_database.admin_sessions() as session:
        assert session.query(Event).count() == before_events
        assert session.query(Task).count() == before_tasks
        assert session.query(TaskGenerationCharge).count() == before_charges


def test_main_cli_exit_codes_query_thread_and_secret_scrubbing(
    host_database: _HostDatabase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    thread_id = uuid4()
    signal_id = uuid4()
    manifest = SynthesisRetrievalManifest(
        authorized_signal_ids=(signal_id,),
        retrieved_signal_ids=(signal_id,),
        omitted_signals=(),
        total_excerpt_chars=0,
        max_signals=6,
        max_total_excerpt_chars=12_000,
        max_chars_per_signal=2_500,
        embedding_space_key="sha256:" + "c" * 64,
        manifest_sha256="sha256:" + "d" * 64,
    )
    packet = GroundedSynthesisPacket(
        team_id=host_database.team_id,
        thread_id=thread_id,
        thread_title="CLI smoke",
        thread_status="active",
        team_world_memory_revision=0,
        query="cli query",
        hypotheses=(),
        evidence_links=(),
        confidence_changes=(),
        retrieved_signal_excerpts=(),
        retrieval_manifest=manifest,
    )
    done_id = _new_task(host_database)
    failed_id = _new_task(host_database)
    worker = _FakeUpdateThreadWorker(
        host_database.admin_sessions,
        {
            done_id: "done",
            failed_id: "duplicate_json_object_key",
        },
    )
    host = _host(
        host_database,
        worker=worker,
        retriever=_FakeSynthesisRetriever(packet),
    )
    monkeypatch.setattr(
        WatchHost,
        "from_config",
        classmethod(lambda _cls, _config: host),
    )
    monkeypatch.setenv("WATCH_RUNTIME_DATABASE_URL", host_database.runtime_url)
    monkeypatch.setenv("WATCH_SNAPSHOT_DIR", str(host_database.snapshot_dir))
    database_password = "cli-db-password-marker"
    api_key = "cli-api-key-marker"
    monkeypatch.setenv(
        "WATCH_RUNTIME_DATABASE_URL",
        host_database.runtime_url.replace(
            os.environ["WATCH_RUNTIME_PASSWORD"], database_password
        ),
    )
    monkeypatch.setenv("WATCH_LLM_BASE_URL", "https://api.example.test/v1")
    monkeypatch.setenv("WATCH_LLM_MODEL", "cli-fake-model")
    monkeypatch.setenv("WATCH_LLM_API_KEY", api_key)
    monkeypatch.setenv("WATCH_LLM_INPUT_RATE", "1")
    monkeypatch.setenv("WATCH_LLM_OUTPUT_RATE", "1")
    monkeypatch.setenv("WATCH_LLM_PRICING_REVISION", "cli-test-v1")

    check_code = main(["check-env", "--verify-least-privilege"])
    check_output = capsys.readouterr().out
    assert check_code == 0
    assert '"passed": true' in check_output
    assert database_password not in check_output
    assert api_key not in check_output

    done_code = main(["run-task", "--task-id", str(done_id)])
    done_output = capsys.readouterr().out
    assert done_code == 0
    assert '"final_status": "done"' in done_output

    failed_code = main(["run-task", "--task-id", str(failed_id)])
    failed_output = capsys.readouterr().out
    assert failed_code == 2
    assert '"final_status": "failed"' in failed_output

    query_code = main(
        [
            "query-thread",
            "--team-id",
            str(host_database.team_id),
            "--thread-id",
            str(thread_id),
            "--query",
            "cli query",
            "--expected-signal-id",
            str(signal_id),
            "--focus-signal-id",
            str(signal_id),
            "--no-reviewed-update-threads",
        ]
    )
    query_output = capsys.readouterr().out
    assert query_code == 0
    assert '"retrieval_audit"' in query_output
    assert (
        host._synthesis_retriever.received_budget.include_reviewed_update_threads
        is False
    )
    assert host._synthesis_retriever.received_focus_signal_ids == (signal_id,)
    assert database_password not in query_output
    assert api_key not in query_output

    config = HostConfig.from_environ(
        {
            "WATCH_RUNTIME_DATABASE_URL": (
                "postgresql+psycopg://watch_runtime:"
                + database_password
                + "@localhost:5432/watch"
            ),
            "WATCH_SNAPSHOT_DIR": str(host_database.snapshot_dir),
            "WATCH_LLM_BASE_URL": "https://api.example.test/v1",
            "WATCH_LLM_MODEL": "cli-fake-model",
            "WATCH_LLM_API_KEY": api_key,
            "WATCH_LLM_INPUT_RATE": "1",
            "WATCH_LLM_OUTPUT_RATE": "1",
            "WATCH_LLM_PRICING_REVISION": "cli-test-v1",
        }
    )
    assert database_password not in repr(config)
    assert api_key not in repr(config)



def test_host_retry_policy_invalid_output_flag_is_strictly_boolean() -> None:
    assert HostRetryPolicy().retry_invalid_model_output is False
    assert (
        HostRetryPolicy(retry_invalid_model_output=True).retry_invalid_model_output
        is True
    )
    with pytest.raises(HostConfigError) as caught:
        HostRetryPolicy(retry_invalid_model_output=1)  # type: ignore[arg-type]
    assert caught.value.reason == "retry_policy_invalid_output_flag_invalid"


def test_run_task_retries_allowlisted_model_output_only_with_explicit_opt_in(
    host_database: _HostDatabase,
) -> None:
    retry_id = _new_task(host_database)
    retry_worker = _FakeUpdateThreadWorker(
        host_database.admin_sessions, {retry_id: "model_output_retry"}
    )
    host = _host(
        host_database,
        worker=retry_worker,
        sleep_fn=lambda _delay: None,
    )
    result = host.run_task(
        retry_id,
        retry_policy=HostRetryPolicy(retry_invalid_model_output=True),
    )
    assert result.final_status == "done"
    assert result.attempts_run == 2
    assert result.attempt_history[0].retryable is True
    assert result.attempt_history[0].failure_reason == (
        "update_thread_model_output_invalid"
    )
    assert result.attempt_history[0].diagnostic_category == (
        "duplicate_json_object_key"
    )
    assert result.attempt_history[0].diagnostic_detail == "key=key"
    assert [entry.charge_status for entry in result.attempt_history] == [
        "reconciled",
        "reconciled",
    ]
    assert retry_worker.runs[retry_id] == 2
    assert retry_worker.provider_calls[retry_id] == 2
    with host_database.admin_sessions() as session:
        charges = list(
            session.scalars(
                select(TaskGenerationCharge)
                .where(TaskGenerationCharge.task_id == retry_id)
                .order_by(TaskGenerationCharge.attempt_count)
            )
        )
        assert [charge.status for charge in charges] == [
            "reconciled",
            "reconciled",
        ]

    limited_id = _new_task(host_database)
    limited_worker = _FakeUpdateThreadWorker(
        host_database.admin_sessions, {limited_id: "model_output_retry"}
    )
    limited = _host(
        host_database,
        worker=limited_worker,
        sleep_fn=lambda _delay: None,
    ).run_task(
        limited_id,
        retry_policy=HostRetryPolicy(
            max_retries_per_task=0,
            retry_invalid_model_output=True,
        ),
    )
    assert limited.final_status == "pending"
    assert limited.attempts_run == 1
    assert limited_worker.runs[limited_id] == 1

    truncated_id = _new_task(host_database)
    truncated_worker = _FakeUpdateThreadWorker(
        host_database.admin_sessions,
        {truncated_id: "generation_truncated_length"},
    )
    truncated = _host(
        host_database,
        worker=truncated_worker,
        sleep_fn=lambda _delay: None,
    ).run_task(
        truncated_id,
        retry_policy=HostRetryPolicy(retry_invalid_model_output=True),
    )
    assert truncated.final_status == "failed"
    assert truncated.attempts_run == 1
    assert truncated_worker.runs[truncated_id] == 1
    assert truncated.attempt_history[0].diagnostic_category == (
        "generation_truncated_length"
    )


def test_run_task_cli_flag_synchronizes_config_worker_and_retry_policy(
    host_database: _HostDatabase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id = _new_task(host_database)
    worker = _FakeUpdateThreadWorker(
        host_database.admin_sessions, {task_id: "model_output_retry"}
    )
    host = _host(
        host_database, worker=worker, sleep_fn=lambda _delay: None
    )
    seen_configs: list[HostConfig] = []
    monkeypatch.setattr(
        WatchHost,
        "from_config",
        classmethod(
            lambda _cls, config: (seen_configs.append(config), host)[1]
        ),
    )
    monkeypatch.setenv("WATCH_RUNTIME_DATABASE_URL", host_database.runtime_url)
    monkeypatch.setenv("WATCH_SNAPSHOT_DIR", str(host_database.snapshot_dir))
    monkeypatch.setenv("WATCH_RETRY_INVALID_MODEL_OUTPUT", "false")
    code = main(
        [
            "run-task",
            "--task-id",
            str(task_id),
            "--retry-invalid-output",
        ]
    )
    output = json.loads(capsys.readouterr().out)
    assert code == 0
    assert output["result"]["final_status"] == "done"
    assert output["result"]["attempts_run"] == 2
    assert len(seen_configs) == 1
    assert seen_configs[0].retry_invalid_model_output is True
    assert worker.runs[task_id] == 2
    parsed_run_pending = host_cli._build_parser().parse_args(
        ["run-pending", "--retry-invalid-output"]
    )
    assert parsed_run_pending.retry_invalid_output is True


def test_run_task_cli_preserves_task_not_finalizable_reason_and_fails_closed(
    host_database: _HostDatabase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id = _new_live_update_thread_task(host_database)
    cli_task_id = _new_live_update_thread_task(host_database)
    worker, provider = _live_update_thread_worker(host_database)

    def fail_finalize(_runtime: TaskRuntime, _observation: Any) -> None:
        raise TaskNotFinalizable("update_thread_generation_receipt_invalid")

    monkeypatch.setattr(TaskRuntime, "finalize", fail_finalize)
    host = _host(host_database, worker=worker)
    monkeypatch.setattr(
        WatchHost,
        "from_config",
        classmethod(lambda _cls, _config: host),
    )
    monkeypatch.setenv("WATCH_RUNTIME_DATABASE_URL", host_database.runtime_url)
    monkeypatch.setenv("WATCH_SNAPSHOT_DIR", str(host_database.snapshot_dir))

    record = host.run_task(task_id)
    assert provider.calls == 1
    assert record.final_status == "running"
    assert len(record.attempt_history) == 1
    assert record.attempt_history[0].outcome == "error"
    assert record.attempt_history[0].failure_reason == (
        "update_thread_generation_receipt_invalid"
    )

    exit_code = main(["run-task", "--task-id", str(cli_task_id)])
    payload = json.loads(capsys.readouterr().out)
    assert provider.calls == 2
    assert exit_code == 1
    assert payload["result"]["final_status"] == "running"
    assert payload["result"]["attempt_history"][0]["outcome"] == "error"
    assert payload["result"]["attempt_history"][0]["failure_reason"] == (
        "update_thread_generation_receipt_invalid"
    )


def test_run_pending_cli_fails_closed_for_running_error_attempt(
    host_database: _HostDatabase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id = _new_live_update_thread_task(host_database)
    with host_database.admin_sessions.begin() as session:
        task = session.get(Task, task_id)
        assert task is not None
        task.created_at = datetime(1900, 1, 1, tzinfo=timezone.utc)

    worker, provider = _live_update_thread_worker(host_database)

    def fail_finalize(_runtime: TaskRuntime, _observation: Any) -> None:
        raise TaskNotFinalizable("update_thread_generation_receipt_invalid")

    monkeypatch.setattr(TaskRuntime, "finalize", fail_finalize)
    host = _host(host_database, worker=worker)
    monkeypatch.setattr(
        WatchHost,
        "from_config",
        classmethod(lambda _cls, _config: host),
    )
    monkeypatch.setenv("WATCH_RUNTIME_DATABASE_URL", host_database.runtime_url)
    monkeypatch.setenv("WATCH_SNAPSHOT_DIR", str(host_database.snapshot_dir))

    exit_code = main(
        [
            "run-pending",
            "--max-tasks",
            "1",
            "--task-type",
            "update_thread",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert provider.calls == 1
    assert exit_code == 1
    assert payload["result"]["failed_count"] == 0
    assert payload["result"]["executed_count"] == 1
    assert payload["result"]["results"][0]["task_id"] == str(task_id)
    assert payload["result"]["results"][0]["action"] == "executed"
    assert payload["result"]["results"][0]["final_status"] == "running"
    assert payload["result"]["results"][0]["attempt_history"][0]["outcome"] == (
        "error"
    )
    assert payload["result"]["results"][0]["attempt_history"][0]["failure_reason"] == (
        "update_thread_generation_receipt_invalid"
    )


def test_run_task_cli_openai_compatible_empty_proposals_succeeds(
    host_database: _HostDatabase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id = _new_live_update_thread_task(host_database)
    worker, provider = _live_update_thread_worker(host_database)
    host = _host(host_database, worker=worker)
    monkeypatch.setattr(
        WatchHost,
        "from_config",
        classmethod(lambda _cls, _config: host),
    )
    monkeypatch.setenv("WATCH_RUNTIME_DATABASE_URL", host_database.runtime_url)
    monkeypatch.setenv("WATCH_SNAPSHOT_DIR", str(host_database.snapshot_dir))

    exit_code = main(["run-task", "--task-id", str(task_id)])
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert provider.calls == 1
    assert payload["result"]["final_status"] == "done"
    assert payload["result"]["attempt_history"][0]["outcome"] == "done"
    with host_database.admin_sessions() as session:
        task = session.get(Task, task_id)
        charge = session.scalar(
            select(TaskGenerationCharge).where(
                TaskGenerationCharge.task_id == task_id
            )
        )
        completed = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == "task_completed",
            )
        )
        assert task is not None and task.status == "done"
        assert charge is not None
        assert charge.provider == "openai_compatible"
        assert charge.status == "reconciled"
        assert completed is not None
        assert completed.payload["result_category"] == "success_no_change"


class _CliEmbeddingProvider:
    def __init__(self) -> None:
        self.space = EmbeddingSpace(
            provider="host-cli-focus-test",
            model="deterministic-four-dimensional",
            revision="r1",
            dimensions=4,
            configuration="host-cli-focus-test-v1",
        )

    def current_space(self) -> EmbeddingSpace:
        return self.space

    def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        return EmbeddingBatch(
            space=self.space,
            vectors=tuple((1.0, 0.0, 0.0, 0.0) for _ in texts),
        )


def test_query_thread_cli_focus_and_reviewed_opt_out_use_real_watch_runtime(
    host_database: _HostDatabase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    provider = _CliEmbeddingProvider()
    thread_id = uuid4()
    signal_id = uuid4()
    now = datetime.now(timezone.utc)
    origin_url = f"https://host-cli.example/reviewed-focus/{signal_id}"
    content = (
        "A reviewed source document with UTF-8 evidence and queryanchor. "
        * 20
    )
    raw = content.encode("utf-8")
    snapshot_ref, snapshot_hash = host_database.snapshot_store.put(raw)
    chunks = chunk_source_text(raw)
    vectors = provider.embed(chunks).vectors

    with host_database.admin_sessions.begin() as session:
        policy = session.scalar(
            select(TeamPolicy).where(TeamPolicy.team_id == host_database.team_id)
        )
        assert policy is not None
        policy.rules = {
            "sources": [{"origin_url": origin_url, "source_type": "fixture"}]
        }
        session.add(
            Thread(
                id=thread_id,
                team_id=host_database.team_id,
                domain="host-cli-test",
                title="Reviewed focus CLI proof",
                status="active",
                created_at=now,
                last_updated_at=now,
            )
        )
        session.flush()
        session.add(
            Signal(
                id=signal_id,
                domain="host-cli-test",
                source_type="fixture",
                origin_url=origin_url,
                fetched_at=now,
                content_hash=snapshot_hash,
                snapshot_ref=snapshot_ref,
            )
        )
        session.flush()
        task_id = uuid4()
        session.add(
            Task(
                id=task_id,
                team_id=host_database.team_id,
                task_type="update_thread",
                status="done",
                attempt_count=1,
                policy_version=1,
                allowed_writes=["EvidenceLink", "Hypothesis", "ConfidenceChange"],
                budget={"max_tool_calls": 0, "max_cost_usd": 0.02},
                completed_at=now,
            )
        )
        session.flush()
        session.add(
            Event(
                id=uuid4(),
                task_id=task_id,
                type="update_thread_requested",
                payload={
                    "team_id": str(host_database.team_id),
                    "thread_id": str(thread_id),
                    "signal_id": str(signal_id),
                    "proposals": [],
                },
                created_at=now,
            )
        )
        for index, chunk_text in enumerate(chunks):
            session.add(
                KnowledgeChunk(
                    id=uuid4(),
                    signal_id=signal_id,
                    chunk_index=index,
                    chunk_text=chunk_text,
                    chunk_hash=text_hash(chunk_text),
                    source_snapshot_ref=snapshot_ref,
                    source_content_hash=snapshot_hash,
                    chunking_version=CHUNKING_VERSION,
                    embedding=list(vectors[index]),
                    embedding_provider=provider.space.provider,
                    embedding_model=provider.space.model,
                    embedding_revision=provider.space.revision,
                    embedding_configuration=provider.space.configuration,
                    embedding_dimensions=provider.space.dimensions,
                    embedding_space_key=provider.space.key,
                )
            )

    knowledge_retriever = HybridKnowledgeRetriever(
        host_database.runtime_sessions,
        host_database.snapshot_store,
        provider,
    )
    synthesis_retriever = GroundedSynthesisRetriever(
        host_database.runtime_sessions,
        host_database.snapshot_store,
        knowledge_retriever,
    )
    host = _host(host_database, retriever=synthesis_retriever)
    monkeypatch.setattr(
        WatchHost,
        "from_config",
        classmethod(lambda _cls, _config: host),
    )
    monkeypatch.setenv("WATCH_RUNTIME_DATABASE_URL", host_database.runtime_url)
    monkeypatch.setenv("WATCH_SNAPSHOT_DIR", str(host_database.snapshot_dir))

    common_args = [
        "query-thread",
        "--team-id",
        str(host_database.team_id),
        "--thread-id",
        str(thread_id),
        "--query",
        "queryanchor",
        "--focus-signal-id",
        str(signal_id),
    ]
    success = main(common_args)
    success_output = capsys.readouterr().out
    assert success == 0
    success_payload = json.loads(success_output)
    assert success_payload["result"]["retrieval_manifest"]["retrieved_signal_ids"] == [
        str(signal_id)
    ]

    opted_out = main(common_args + ["--no-reviewed-update-threads"])
    opted_out_output = capsys.readouterr().out
    assert opted_out != 0
    assert "focus_signal_unauthorized" in opted_out_output

    unauthorized = main(
        common_args[:-2] + ["--focus-signal-id", str(uuid4())]
    )
    unauthorized_output = capsys.readouterr().out
    assert unauthorized != 0
    assert "focus_signal_unauthorized" in unauthorized_output


@pytest.mark.parametrize(
    "value",
    [True, float("nan"), float("inf"), float("-inf"), 0.99, 8.01],
)
def test_host_retry_policy_rejects_invalid_backoff_factor(value: object) -> None:
    with pytest.raises(HostConfigError) as caught:
        HostRetryPolicy(retry_backoff_factor=value)  # type: ignore[arg-type]
    assert caught.value.reason == "retry_policy_backoff_factor_invalid"


@pytest.mark.parametrize(
    "max_delay",
    [True, float("nan"), float("inf"), -0.01, 4.99, 120.01],
)
def test_host_retry_policy_rejects_invalid_max_retry_delay(max_delay: object) -> None:
    with pytest.raises(HostConfigError) as caught:
        HostRetryPolicy(
            retry_delay_seconds=5.0,
            max_retry_delay_seconds=max_delay,  # type: ignore[arg-type]
        )
    assert caught.value.reason == "retry_policy_max_delay_invalid"


def test_host_retry_policy_coerces_backoff_fields_to_float() -> None:
    policy = HostRetryPolicy(
        retry_delay_seconds=3,
        retry_backoff_factor=3,
        max_retry_delay_seconds=12,
    )
    assert policy.retry_delay_seconds == 3.0
    assert policy.retry_backoff_factor == 3.0
    assert policy.max_retry_delay_seconds == 12.0
    assert type(policy.retry_backoff_factor) is float
    assert type(policy.max_retry_delay_seconds) is float


def test_run_task_applies_capped_exponential_retry_backoff_and_keeps_failures(
    host_database: _HostDatabase,
) -> None:
    task_id = _new_task(host_database)
    worker = _FakeUpdateThreadWorker(
        host_database.admin_sessions, {task_id: "transient_twice"}
    )
    sleep_calls: list[float] = []
    host = _host(host_database, worker=worker, sleep_fn=sleep_calls.append)

    result = host.run_task(
        task_id,
        retry_policy=HostRetryPolicy(
            max_retries_per_task=2,
            retry_delay_seconds=5.0,
            retry_backoff_factor=3.0,
            max_retry_delay_seconds=12.0,
        ),
    )

    assert sleep_calls == [5.0, 12.0]
    assert result.action == "executed"
    assert result.final_status == "done"
    assert result.attempts_run == 3
    assert [entry.attempt_number for entry in result.attempt_history] == [1, 2, 3]
    assert [entry.outcome for entry in result.attempt_history] == [
        "pending_retry_scheduled",
        "pending_retry_scheduled",
        "done",
    ]
    assert [entry.failure_reason for entry in result.attempt_history] == [
        _RETRY_REASON,
        _RETRY_REASON,
        None,
    ]
    assert [entry.retryable for entry in result.attempt_history] == [True, True, False]
    assert worker.runs[task_id] == 3
    assert worker.provider_calls[task_id] == 3
    failures = [
        event
        for event in _task_events(host_database, task_id)
        if event["type"] == "task_attempt_failed"
    ]
    assert [event["payload"]["attempt_count"] for event in failures] == [1, 2]
    assert [event["payload"]["failure_reason"] for event in failures] == [
        _RETRY_REASON,
        _RETRY_REASON,
    ]


def test_retry_backoff_cli_flags_parse_and_wire_for_run_task_and_run_pending(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id = uuid4()
    retry_flags = ["--retry-backoff", "2.5", "--max-retry-delay", "8.0"]
    parsed_task = host_cli._build_parser().parse_args(
        ["run-task", "--task-id", str(task_id), *retry_flags]
    )
    parsed_pending = host_cli._build_parser().parse_args(
        ["run-pending", *retry_flags]
    )
    assert parsed_task.retry_backoff == parsed_pending.retry_backoff == 2.5
    assert parsed_task.max_retry_delay == parsed_pending.max_retry_delay == 8.0

    captured_policies: list[HostRetryPolicy] = []

    def fake_run_task(task_uuid: UUID, *, retry_policy: HostRetryPolicy):
        captured_policies.append(retry_policy)
        return host_cli.TaskExecutionRecord(
            task_id=task_uuid,
            task_type="update_thread",
            action="executed",
            initial_status="pending",
            final_status="done",
            attempts_run=1,
            attempt_history=(),
        )

    def fake_run_pending(
        *,
        max_tasks: int,
        task_types: Sequence[str] | None,
        retry_policy: HostRetryPolicy,
    ):
        captured_policies.append(retry_policy)
        return host_cli.RunPendingReport(
            scanned_count=0,
            executed_count=0,
            done_count=0,
            pending_count=0,
            failed_count=0,
            skipped_count=0,
            max_tasks=max_tasks,
            results=(),
        )

    fake_host = SimpleNamespace(
        run_task=fake_run_task,
        run_pending=fake_run_pending,
        close=lambda: None,
    )
    monkeypatch.setattr(
        WatchHost,
        "from_config",
        classmethod(lambda _cls, _config: fake_host),
    )
    monkeypatch.setenv(
        "WATCH_RUNTIME_DATABASE_URL",
        "postgresql://watch_runtime@localhost:5432/watch",
    )
    monkeypatch.setenv("WATCH_SNAPSHOT_DIR", str(tmp_path))

    assert main(["run-task", "--task-id", str(task_id), *retry_flags]) == 0
    capsys.readouterr()
    assert main(["run-pending", *retry_flags]) == 0
    capsys.readouterr()

    assert len(captured_policies) == 2
    for policy in captured_policies:
        assert policy.retry_backoff_factor == 2.5
        assert policy.max_retry_delay_seconds == 8.0
