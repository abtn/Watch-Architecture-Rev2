"""PostgreSQL proofs for immutable TaskKnowledgeReference attribution."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import DBAPIError

from core.context_assembly import TaskContextAssembler
from core.knowledge_index import (
    HybridKnowledgeRetriever,
    TeamExperienceIndexer,
)
from core.knowledge_use import (
    KnowledgeUseAttributionService,
    KnowledgeUseConflictError,
    KnowledgeUseValidationError,
    TaskKnowledgeReferenceRequest,
)
from core.models import Event, KnowledgeItem, LearningChange, Task, Team
from tests.test_team_experience import FakeEmbeddingProvider, TeamExperienceEnv

pytestmark = pytest.mark.isolated_db


@pytest.fixture
def attribution_env(session_factory: Any, snapshot_store: Any) -> Any:
    env = TeamExperienceEnv(session_factory, snapshot_store)
    env.create()
    # Isolated DB disposal removes the fixture rows after each test. Skipping
    # row-by-row cleanup is required because immutable FK evidence is retained.
    return env


def _prepare_context(env: Any) -> tuple[UUID, UUID, dict[str, Any]]:
    item_id = env.add_accepted_item()
    provider = FakeEmbeddingProvider()
    indexed = TeamExperienceIndexer(
        env.session_factory, provider
    ).index_knowledge_item(item_id)
    assert indexed.outcome == "indexed"
    task_id = env.add_strategy_task(
        "Alpha practice for repeatable source review"
    )
    context = TaskContextAssembler(
        env.session_factory,
        env.snapshot_store,
        HybridKnowledgeRetriever(
            env.session_factory, env.snapshot_store, provider
        ),
    ).assemble(task_id)
    entries = [
        entry
        for entry in context.manifest["selected"]
        if entry.get("logical_core") == "team_experience"
        and entry.get("knowledge_item_id") == str(item_id)
    ]
    assert entries
    selected_entry = dict(entries[0])
    selected_entry["context_event_id"] = str(context.event_id)
    return task_id, item_id, selected_entry


def _request(
    env: Any,
    task_id: UUID,
    item_id: UUID,
    entry: dict[str, Any],
) -> TaskKnowledgeReferenceRequest:
    return TaskKnowledgeReferenceRequest(
        task_id=task_id,
        team_id=env.team_id,
        context_event_id=UUID(entry["context_event_id"])
        if entry.get("context_event_id")
        else None,
        claim_id="claim-alpha-01",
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


def _service(env: Any) -> KnowledgeUseAttributionService:
    return KnowledgeUseAttributionService(
        env.session_factory, env.snapshot_store
    )


def _sqlstate(error: DBAPIError) -> str | None:
    return getattr(error.orig, "sqlstate", None) or getattr(
        error.orig, "pgcode", None
    )


def test_migration_round_trip_single_head_and_read_only_role_grants(
    database_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_path = Path(__file__).resolve().parents[1] / "alembic.ini"
    config = Config(str(config_path))
    monkeypatch.setenv(
        "DATABASE_URL",
        database_engine.url.render_as_string(hide_password=False),
    )
    assert ScriptDirectory.from_config(config).get_heads() == [
        "0028_rw4_ku_claim_attribution"
    ]

    with database_engine.begin() as connection:
        connection.exec_driver_sql("SET ROLE watch_owner")
        downgrade_config = Config(str(config_path))
        downgrade_config.attributes["connection"] = connection
        command.downgrade(
            downgrade_config, "0027_rw4_5_thread_reactivated_event"
        )
    with database_engine.connect() as connection:
        assert connection.scalar(
            text("SELECT version_num FROM alembic_version")
        ) == "0027_rw4_5_thread_reactivated_event"

    with database_engine.begin() as connection:
        connection.exec_driver_sql("SET ROLE watch_owner")
        upgrade_config = Config(str(config_path))
        upgrade_config.attributes["connection"] = connection
        command.upgrade(upgrade_config, "0028_rw4_ku_claim_attribution")
    with database_engine.connect() as connection:
        assert connection.scalar(
            text("SELECT version_num FROM alembic_version")
        ) == "0028_rw4_ku_claim_attribution"
        for table_name in (
            "task_knowledge_references",
            "knowledge_use_assessments",
        ):
            assert connection.scalar(
                text("SELECT to_regclass(:table_name) IS NOT NULL"),
                {"table_name": f"public.{table_name}"},
            )

        for role_name in ("watch_runtime", "watch_test_app"):
            role_exists = connection.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_roles "
                    "WHERE rolname = :role_name)"
                ),
                {"role_name": role_name},
            )
            if not role_exists:
                continue
            for table_name in (
                "task_knowledge_references",
                "knowledge_use_assessments",
            ):
                privileges = connection.execute(
                    text(
                        "SELECT "
                        "has_table_privilege(:role_name, :table_name, 'SELECT'), "
                        "has_table_privilege(:role_name, :table_name, 'INSERT'), "
                        "has_table_privilege(:role_name, :table_name, 'UPDATE'), "
                        "has_table_privilege(:role_name, :table_name, 'DELETE'), "
                        "has_table_privilege(:role_name, :table_name, 'TRUNCATE')"
                    ),
                    {
                        "role_name": role_name,
                        "table_name": f"public.{table_name}",
                    },
                ).one()
                assert privileges == (True, False, False, False, False)


def test_reference_records_exact_context_pins_and_replays(
    attribution_env: Any,
) -> None:
    env = attribution_env
    task_id, item_id, entry = _prepare_context(env)
    request = _request(env, task_id, item_id, entry)
    service = _service(env)

    def canonical_state(session):
        team = session.get(Team, env.team_id)
        item = session.get(KnowledgeItem, item_id)
        task = session.get(Task, task_id)
        assert team is not None and item is not None and task is not None
        changes = session.scalars(
            select(LearningChange).where(
                LearningChange.id.in_(
                    [
                        request.origin_learning_change_id,
                        request.current_learning_change_id,
                    ]
                )
            )
        ).all()
        events = session.scalars(
            select(Event).where(Event.task_id == task_id)
        ).all()
        return (
            (team.id, team.domain, team.status, team.world_memory_revision),
            (
                item.id, item.team_id, item.status, item.version,
                item.origin_learning_change_id, item.current_learning_change_id,
            ),
            (
                task.id, task.team_id, task.status, task.attempt_count,
                task.completed_at,
            ),
            tuple(
                (row.id, row.status, row.operation, row.target_id, row.committed_state)
                for row in changes
            ),
            tuple((event.id, event.type, event.payload) for event in events),
        )

    with env.session_factory() as session:
        before = canonical_state(session)
        event_ids = tuple(row[0] for row in before[4])

    with env.session_factory() as session:
        context_event = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == "context_assembled",
            )
        )
        assert context_event is not None
        wrong_event_id = UUID(int=context_event.id.int + 1)
    with pytest.raises(
        KnowledgeUseValidationError, match="context_event_mismatch"
    ):
        service.record_task_knowledge_reference(
            TaskKnowledgeReferenceRequest(
                **{**request.__dict__, "context_event_id": wrong_event_id}
            )
        )

    created = service.record_task_knowledge_reference(request)
    replayed = service.record_task_knowledge_reference(request)
    assert created.reference_id == replayed.reference_id
    assert created.replayed is False
    assert replayed.replayed is True
    with pytest.raises(
        KnowledgeUseConflictError,
        match="task_knowledge_reference_conflict",
    ):
        service.record_task_knowledge_reference(
            TaskKnowledgeReferenceRequest(
                **{
                    **request.__dict__,
                    "claim_text_hash": "sha256:" + "b" * 64,
                }
            )
        )

    with env.session_factory() as session:
        assert canonical_state(session) == before
        assert tuple(
            event.id
            for event in session.scalars(
                select(Event).where(Event.task_id == task_id)
            ).all()
        ) == event_ids


def test_reference_race_has_one_row_and_one_replay(
    attribution_env: Any,
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    env = attribution_env
    task_id, item_id, entry = _prepare_context(env)
    request = _request(env, task_id, item_id, entry)
    barrier = Barrier(2)
    service = _service(env)

    def record():
        barrier.wait(timeout=20)
        return service.record_task_knowledge_reference(request)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: record(), range(2)))
    assert results[0].reference_id == results[1].reference_id
    assert sorted(result.replayed for result in results) == [False, True]


def test_reference_remains_valid_after_item_is_retired_and_superseded(
    attribution_env: Any,
) -> None:
    env = attribution_env
    task_id, item_id, entry = _prepare_context(env)
    request = _request(env, task_id, item_id, entry)
    successor_id = env.add_accepted_item(
        title="Successor alpha practice",
        statement="Use the successor practice for later reviews.",
        body="The successor preserves the historical predecessor.",
    )
    with env.session_factory.begin() as session:
        predecessor = session.get(KnowledgeItem, item_id)
        successor = session.get(KnowledgeItem, successor_id)
        assert predecessor is not None and successor is not None
        predecessor.status = "retired"
        predecessor.superseded_by_id = successor_id
        successor.supersedes_item_id = item_id

    service = _service(env)
    created = service.record_task_knowledge_reference(request)
    replayed = service.record_task_knowledge_reference(request)
    assert created.reference_id == replayed.reference_id
    assert created.replayed is False
    assert replayed.replayed is True


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"claim_id": "   "}, "claim_id_invalid"),
        ({"claim_id": "c" * 129}, "claim_id_invalid"),
        ({"claim_text_hash": "sha256:bad"}, "claim_text_hash_invalid"),
        ({"content_hash_scheme": " "}, "content_hash_scheme_invalid"),
        ({"knowledge_item_version": 0}, "knowledge_item_version_invalid"),
        (
            {"knowledge_item_content_hash": "sha256:bad"},
            "knowledge_item_content_hash_invalid",
        ),
        ({"chunk_hash": "sha256:bad"}, "chunk_hash_invalid"),
    ],
)
def test_reference_rejects_invalid_claim_and_hash_fields(
    attribution_env: Any,
    change: dict[str, Any],
    reason: str,
) -> None:
    env = attribution_env
    task_id, item_id, entry = _prepare_context(env)
    request = _request(env, task_id, item_id, entry)
    request = TaskKnowledgeReferenceRequest(**{**request.__dict__, **change})
    with pytest.raises(KnowledgeUseValidationError, match=reason):
        _service(env).record_task_knowledge_reference(request)


def test_reference_rejects_absent_item_wrong_provenance_and_cross_team(
    attribution_env: Any,
) -> None:
    env = attribution_env
    task_id, item_id, entry = _prepare_context(env)
    service = _service(env)
    request = _request(env, task_id, item_id, entry)
    absent_id = env.add_accepted_item(title="Not selected into this Context")
    absent = TaskKnowledgeReferenceRequest(
        **{**request.__dict__, "knowledge_item_id": absent_id}
    )
    with pytest.raises(
        KnowledgeUseValidationError,
        match="knowledge_item_not_in_context_manifest",
    ):
        service.record_task_knowledge_reference(absent)

    pin_mismatches = (
        {"knowledge_item_version": request.knowledge_item_version + 1},
        {"knowledge_item_content_hash": "sha256:" + "c" * 64},
        {"origin_learning_change_id": UUID(int=1)},
        {"current_learning_change_id": UUID(int=2)},
        {"chunk_id": UUID(int=3)},
        {"chunk_hash": "sha256:" + "d" * 64},
    )
    for changes in pin_mismatches:
        mismatch = TaskKnowledgeReferenceRequest(
            **{**request.__dict__, **changes}
        )
        with pytest.raises(
            KnowledgeUseValidationError,
            match="knowledge_item_version_or_provenance_mismatch",
        ):
            service.record_task_knowledge_reference(mismatch)

    cross_team = TaskKnowledgeReferenceRequest(
        **{**request.__dict__, "team_id": UUID(int=987654321)}
    )
    with pytest.raises(KnowledgeUseValidationError, match="task_team_mismatch"):
        service.record_task_knowledge_reference(cross_team)


def test_reference_rejects_tampered_snapshot_and_context_event_mismatch(
    attribution_env: Any,
) -> None:
    env = attribution_env
    task_id, item_id, entry = _prepare_context(env)
    request = _request(env, task_id, item_id, entry)
    service = _service(env)
    with env.session_factory() as session:
        event = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == "context_assembled",
            )
        )
        assert event is not None
        reference = event.payload["snapshot_ref"]
    digest = reference.rsplit("/", 1)[1]
    snapshot_path = env.snapshot_store._path_for_digest(digest)
    original_bytes = snapshot_path.read_bytes()
    snapshot_path.write_bytes(b"tampered Context Snapshot bytes")

    with pytest.raises(
        KnowledgeUseValidationError,
        match="context_snapshot_integrity_failure",
    ):
        service.record_task_knowledge_reference(request)

    snapshot_path.write_bytes(original_bytes)


def test_reference_db_triggers_reject_update_delete_and_truncate(
    attribution_env: Any,
    database_engine: Engine,
) -> None:
    env = attribution_env
    task_id, item_id, entry = _prepare_context(env)
    result = _service(env).record_task_knowledge_reference(
        _request(env, task_id, item_id, entry)
    )
    statements = (
        (
            "UPDATE public.task_knowledge_references "
            "SET claim_id = 'changed' WHERE id = :id",
            {"id": result.reference_id},
        ),
        (
            "DELETE FROM public.task_knowledge_references WHERE id = :id",
            {"id": result.reference_id},
        ),
        ("TRUNCATE public.task_knowledge_references CASCADE", {}),
    )
    for statement, parameters in statements:
        with pytest.raises(DBAPIError) as raised:
            with database_engine.begin() as connection:
                connection.execute(text(statement), parameters)
        assert _sqlstate(raised.value) == "55000"
