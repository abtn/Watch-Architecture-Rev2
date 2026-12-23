"""Isolated positive and negative proof for optional watch_runtime DML."""

from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from threading import Event as ThreadEvent
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from core.embeddings import EmbeddingBatch, EmbeddingSpace
from core.generation import (
    INPUT_USD_PER_MILLION_TOKENS,
    OUTPUT_USD_PER_MILLION_TOKENS,
    GenerationCostQuote,
    GenerationResult,
    GenerationUsage,
)
from core.knowledge_index import SignalIndexer
from core.models import (
    ConfidenceChange,
    Event,
    EvidenceLink,
    Hypothesis,
    Signal,
    Task,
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
from core.update_thread import UpdateThreadTaskRequest
from core.update_thread_worker import UpdateThreadWorker
from core.world_memory import (
    ConfidenceChangeProposal,
    EvidenceLinkProposal,
    HypothesisCreateProposal,
    OperatorUpdateRequest,
)
from scripts.provision_runtime_dml import provision_runtime_dml

_CONTENT = b"Market report: supply increased by 5 percent."
_QUOTE = "supply increased by 5 percent"
_IMMUTABLE_UPDATE_CASES = {
    "signals": "content_hash",
    "events": "type",
    "team_policies": "version",
    "evidence_links": "stance",
    "confidence_changes": "to_confidence",
    "signal_dispositions": "disposition",
}


class _F1EmbeddingProvider:
    def __init__(self) -> None:
        self._space = EmbeddingSpace(
            provider="f1-test",
            model="f1-deterministic",
            revision="f1-r1",
            dimensions=4,
            configuration="f1-test-embedding-v1",
        )

    def current_space(self) -> EmbeddingSpace:
        return self._space

    def embed(self, texts: tuple[str, ...] | list[str]) -> EmbeddingBatch:
        return EmbeddingBatch(
            space=self._space,
            vectors=tuple((0.5, 0.5, 0.5, 0.5) for _ in texts),
        )


class _F1UpdateThreadProvider:
    provider_name = "watch_test_fake"
    model = "watch-rw3-update-thread-fake"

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
            maximum_output_tokens=128,
            input_usd_per_million_tokens=INPUT_USD_PER_MILLION_TOKENS,
            output_usd_per_million_tokens=OUTPUT_USD_PER_MILLION_TOKENS,
            pricing_revision="watch-rw3-update-thread-fake-v1",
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
        self.calls += 1
        return GenerationResult(
            content={},
            model=self.model,
            usage=GenerationUsage(
                input_tokens=100,
                output_tokens=20,
                estimated_cost_usd=Decimal("0"),
            ),
            elapsed_seconds=0.001,
            request_id="watch-f1-fake-request",
            raw_content='{"proposals":[]}',
        )


def _psycopg_url(url: object) -> str:
    return make_url(str(url)).set(drivername="postgresql").render_as_string(
        hide_password=False
    )


def _assert_sqlstate(
    engine,
    statement: str,
    params: dict[str, object] | None,
    expected_sqlstate: str,
) -> None:
    with engine.connect() as connection:
        try:
            connection.execute(text(statement), params or {})
            connection.commit()
        except DBAPIError as error:
            connection.rollback()
            assert getattr(error.orig, "sqlstate", None) == expected_sqlstate
        else:
            connection.rollback()
            pytest.fail(
                f"Expected SQLSTATE {expected_sqlstate} for statement: {statement}"
            )


def _wait_for_blocker(
    admin_engine,
    waiter_pid: int,
    timeout_seconds: float = 8.0,
) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        with admin_engine.connect() as connection:
            blockers = connection.scalar(
                text("SELECT pg_blocking_pids(:pid)"),
                {"pid": waiter_pid},
            )
        if blockers:
            return True
        time.sleep(0.025)
    return False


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
                        "GRANT CONNECT ON DATABASE {} TO watch_migrator, watch_runtime"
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


def _seed_probe_rows(
    admin_session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> dict[str, UUID | str]:
    now = datetime.now(timezone.utc)
    team_id, policy_id, source_task_id, signal_id, thread_id, event_id = (
        uuid4() for _ in range(6)
    )
    hypothesis_id, evidence_id = uuid4(), uuid4()
    snapshot_ref, snapshot_hash = snapshot_store.put(_CONTENT)
    quote_start = _CONTENT.decode("utf-8").index(_QUOTE)
    with admin_session_factory.begin() as session:
        session.add(
            Team(id=team_id, domain="f1-runtime-test", status="active")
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
        session.flush()
        session.add(
            Task(
                id=source_task_id,
                team_id=team_id,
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
                domain="f1-runtime-test",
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
                team_id=team_id,
                domain="f1-runtime-test",
                title="Supply conditions",
                status="active",
            )
        )
        session.flush()
        session.add(
            Hypothesis(
                id=hypothesis_id,
                team_id=team_id,
                thread_id=thread_id,
                statement="Supply is increasing.",
                status="active",
                confidence="low",
                created_at=now,
                last_touched_at=now,
            )
        )
        session.flush()
        session.add(
            EvidenceLink(
                id=evidence_id,
                team_id=team_id,
                subject_kind="hypothesis",
                evaluation_id=None,
                hypothesis_id=hypothesis_id,
                originating_task_id=source_task_id,
                source_kind="signal",
                outcome_id=None,
                signal_id=signal_id,
                snapshot_ref=snapshot_ref,
                snapshot_hash=snapshot_hash,
                stance="supports",
                quote_text=_QUOTE,
                quote_start=quote_start,
                quote_end=quote_start + len(_QUOTE),
                reference_key="sha256:" + "a" * 64,
                created_at=now,
            )
        )
        session.add(
            Event(
                id=event_id,
                task_id=source_task_id,
                type="f1_runtime_lock_target",
                payload={"probe": "F1"},
                created_at=now,
            )
        )
    return {
        "team_id": team_id,
        "source_task_id": source_task_id,
        "signal_id": signal_id,
        "thread_id": thread_id,
        "event_id": event_id,
        "hypothesis_id": hypothesis_id,
        "evidence_id": evidence_id,
        "snapshot_ref": snapshot_ref,
        "snapshot_hash": snapshot_hash,
    }


def test_f1_runtime_least_privilege_real_login_and_workflow_proof(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    required = (
        "DATABASE_ADMIN_URL",
        "WATCH_MIGRATOR_PASSWORD",
        "WATCH_RUNTIME_PASSWORD",
    )
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        pytest.skip("F1 probe requires " + ", ".join(missing))

    admin_url_text = os.environ["DATABASE_ADMIN_URL"]
    database_name = f"watch_f1_probe_{uuid4().hex}"
    probe_admin_url = ""
    maintenance_url = ""
    admin_engine = None
    runtime_engine = None
    database_created = False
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
        monkeypatch.setenv(
            "DATABASE_URL",
            migration_url.render_as_string(hide_password=False),
        )
        repository_root = Path(__file__).resolve().parents[1]
        alembic_config = Config(str(repository_root / "alembic.ini"))
        command.upgrade(alembic_config, "head")

        with psycopg.connect(_psycopg_url(probe_admin_url)) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT
                      has_schema_privilege(
                        'watch_runtime', 'watch_runtime_locks', 'USAGE'
                      ),
                      has_function_privilege(
                        'watch_runtime',
                        'watch_runtime_locks.lock_signal_mode(uuid,text)',
                        'EXECUTE'
                      )
                    """
                )
                assert cursor.fetchone() == (False, False)
                cursor.execute(
                    """
                    SELECT count(*)
                    FROM pg_proc p
                    JOIN pg_namespace n ON n.oid = p.pronamespace
                    WHERE n.nspname = 'watch_runtime_locks'
                      AND p.prosecdef
                    """
                )
                assert cursor.fetchone()[0] == 7

        provision_result = provision_runtime_dml(
            probe_admin_url, opt_in="1"
        )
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
        )
        runtime_engine = create_engine(runtime_url, pool_pre_ping=True)
        runtime_session_factory = sessionmaker(
            bind=runtime_engine,
            expire_on_commit=False,
            info={"watch_runtime_lock_helpers": True},
        )
        admin_session_factory = sessionmaker(
            bind=admin_engine,
            expire_on_commit=False,
        )
        snapshot_store = SnapshotStore(tmp_path / database_name / "snapshots")
        seeded = _seed_probe_rows(admin_session_factory, snapshot_store)
        signal_id = seeded["signal_id"]
        event_id = seeded["event_id"]
        team_id = seeded["team_id"]
        thread_id = seeded["thread_id"]
        hypothesis_id = seeded["hypothesis_id"]
        evidence_id = seeded["evidence_id"]
        assert isinstance(signal_id, UUID)
        assert isinstance(event_id, UUID)
        assert isinstance(team_id, UUID)
        assert isinstance(thread_id, UUID)
        assert isinstance(hypothesis_id, UUID)
        assert isinstance(evidence_id, UUID)

        with runtime_session_factory() as session:
            assert session.scalar(text("SELECT current_user")) == "watch_runtime"
            assert session.info.get("watch_runtime_lock_helpers") is True

        # The SECURITY DEFINER helper retains the requested row lock until the
        # caller's transaction ends, even after the helper SELECT has returned.
        with runtime_engine.connect() as holder:
            holder_transaction = holder.begin()
            holder.execute(
                text(
                    "SELECT * FROM watch_runtime_locks.lock_signal_mode("
                    ":id, 'update')"
                ),
                {"id": signal_id},
            ).all()
            waiter_started = ThreadEvent()
            waiter_pid: list[int] = []

            def wait_for_signal_lock() -> int:
                with runtime_engine.begin() as waiter:
                    pid = waiter.scalar(text("SELECT pg_backend_pid()"))
                    assert isinstance(pid, int)
                    waiter_pid.append(pid)
                    waiter_started.set()
                    waiter.execute(
                        text(
                            "SELECT * FROM watch_runtime_locks.lock_signal_mode("
                            ":id, 'update')"
                        ),
                        {"id": signal_id},
                    ).all()
                    return pid

            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(wait_for_signal_lock)
                blocked = False
                try:
                    assert waiter_started.wait(timeout=8)
                    assert waiter_pid
                    blocked = _wait_for_blocker(admin_engine, waiter_pid[0])
                finally:
                    holder_transaction.commit()
                assert blocked
                assert future.result(timeout=12) == waiter_pid[0]

        # Both Event lock strengths are callable through the real runtime login.
        with runtime_session_factory.begin() as session:
            for exclusive in (True, False):
                locked_event = session.scalar(
                    select(Event)
                    .from_statement(
                        text(
                            "SELECT * FROM watch_runtime_locks.lock_event("
                            ":id, :exclusive)"
                        )
                    )
                    .execution_options(populate_existing=True),
                    {"id": event_id, "exclusive": exclusive},
                )
                assert locked_event is not None and locked_event.id == event_id

        # Immutable Signal indexing takes FOR UPDATE via the owner-controlled
        # function, then replaces only the rebuildable projection.
        indexed = SignalIndexer(
            runtime_session_factory,
            snapshot_store,
            _F1EmbeddingProvider(),
        ).index_signal(signal_id)
        assert indexed.outcome == "indexed"
        assert indexed.chunk_count > 0

        principal = TrustedOperatorPrincipal(
            issuer="https://host.example/identity",
            subject="f1-runtime-probe",
            grants=frozenset(
                {
                    OperatorGrant(team_id, "operator_update"),
                    OperatorGrant(team_id, "request_update_thread"),
                }
            ),
        )
        new_hypothesis_id = uuid4()
        quote_start = _CONTENT.decode("utf-8").index(_QUOTE)
        operator_request = OperatorUpdateRequest(
            thread_id=thread_id,
            idempotency_key=uuid4(),
            proposals=[
                HypothesisCreateProposal(
                    kind="hypothesis_create",
                    key="f1-create-hypothesis",
                    hypothesis_id=new_hypothesis_id,
                    statement="Supply increased according to the source.",
                ),
                EvidenceLinkProposal(
                    kind="evidence_link_add",
                    key="f1-add-evidence",
                    hypothesis_id=new_hypothesis_id,
                    source_kind="signal",
                    signal_id=signal_id,
                    stance="supports",
                    quote_text=_QUOTE,
                    quote_start=quote_start,
                    quote_end=quote_start + len(_QUOTE),
                ),
                ConfidenceChangeProposal(
                    kind="confidence_change",
                    key="f1-raise-confidence",
                    hypothesis_id=hypothesis_id,
                    evidence_link_id=evidence_id,
                    to_confidence="moderate",
                ),
            ],
        )
        adapter = OperatorApplicationAdapter(
            runtime_session_factory, snapshot_store
        )
        operator_result = adapter.operator_update(principal, operator_request)
        assert operator_result.task_status == "done"
        assert operator_result.committed_count == 3
        with runtime_session_factory() as session:
            assert session.get(Hypothesis, new_hypothesis_id) is not None
            updated_hypothesis = session.get(Hypothesis, hypothesis_id)
            assert updated_hypothesis is not None
            assert updated_hypothesis.confidence == "moderate"
            assert session.scalar(
                select(ConfidenceChange.id).where(
                    ConfidenceChange.created_by_task_id == operator_result.task_id
                )
            ) is not None

        # The Task creator and worker use TeamPolicy's runtime lock capability
        # and commit the normal receipt/charge/proposal/terminal Event lifecycle.
        update_thread_request = UpdateThreadTaskRequest(
            thread_id=thread_id,
            idempotency_key=uuid4(),
        )
        created = adapter.create_update_thread_task(
            principal, update_thread_request
        )
        provider = _F1UpdateThreadProvider()
        worker_result = UpdateThreadWorker(
            runtime_session_factory, snapshot_store, provider
        ).run(created.task_id)
        assert worker_result.task_id == created.task_id
        assert provider.calls == 1

        # Direct row-locking on immutable base tables is forbidden; only the
        # audited helper functions can take those locks for watch_runtime.
        _assert_sqlstate(
            runtime_engine,
            "SELECT * FROM public.signals WHERE id = :id FOR UPDATE",
            {"id": signal_id},
            "42501",
        )
        _assert_sqlstate(
            runtime_engine,
            "SELECT * FROM public.events WHERE id = :id FOR UPDATE",
            {"id": event_id},
            "42501",
        )
        for table_name, column_name in _IMMUTABLE_UPDATE_CASES.items():
            _assert_sqlstate(
                runtime_engine,
                f"UPDATE public.{table_name} SET {column_name} = "
                f"{column_name} WHERE false",
                None,
                "42501",
            )
        _assert_sqlstate(
            runtime_engine,
            "UPDATE public.teams SET domain = domain WHERE false",
            None,
            "42501",
        )
        _assert_sqlstate(
            runtime_engine,
            "UPDATE public.threads SET title = title WHERE false",
            None,
            "42501",
        )
        for table_name in ("signals", "events", "hypotheses"):
            _assert_sqlstate(
                runtime_engine,
                f"DELETE FROM public.{table_name} WHERE false",
                None,
                "42501",
            )
        _assert_sqlstate(
            runtime_engine,
            "TRUNCATE TABLE public.tasks",
            None,
            "42501",
        )
        _assert_sqlstate(
            runtime_engine,
            "CREATE TABLE public.f1_runtime_forbidden(id integer)",
            None,
            "42501",
        )
        _assert_sqlstate(
            runtime_engine,
            "SET ROLE watch_owner",
            None,
            "42501",
        )
        _assert_sqlstate(
            runtime_engine,
            "SET session_replication_role = replica",
            None,
            "42501",
        )
        _assert_sqlstate(
            runtime_engine,
            "SELECT * FROM watch_runtime_locks.lock_signal_mode(:id, 'bogus')",
            {"id": signal_id},
            "22023",
        )
    finally:
        if runtime_engine is not None:
            runtime_engine.dispose()
        if admin_engine is not None:
            admin_engine.dispose()
        if database_created and maintenance_url:
            _drop_probe_database(maintenance_url, database_name)
