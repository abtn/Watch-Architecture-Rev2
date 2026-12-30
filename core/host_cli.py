"""Minimal, bounded CLI composition root for Watch runtime operations."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import time
from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, dataclass, field, is_dataclass, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, NoReturn, cast
from uuid import UUID

from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from core.dispatcher import TaskDispatcher
from core.embeddings import OpenAICompatibleEmbeddingProvider
from core.generation import (
    OpenAICompatibleGenerationConfig,
    OpenAICompatibleGenerationProvider,
)
from core.generation_cost import (
    AuthorizedUpdateThreadRateCard,
    TaskGenerationCostService,
)
from core.knowledge_index import HybridKnowledgeRetriever
from core.models import Event, Task, TaskGenerationCharge
from core.snapshot_store import SnapshotStore
from core.source_fetch import RestrictedFetcher
from core.synthesis_retrieval import (
    GroundedSynthesisRetriever,
    SynthesisRetrievalBudget,
    evaluate_retrieval_audit,
)
from core.task_runtime import TaskNotFinalizable, TaskRuntime
from core.update_thread_context import UpdateThreadContextAssembler
from core.update_thread_worker import (
    RETRYABLE_MODEL_OUTPUT_CATEGORIES,
    UpdateThreadWorker,
)

DEFAULT_RETRYABLE_UPDATE_THREAD_REASONS = frozenset(
    {
        "openai_compatible_http_408",
        "openai_compatible_http_409",
        "openai_compatible_http_425",
        "openai_compatible_http_429",
        "openai_compatible_http_500",
        "openai_compatible_http_502",
        "openai_compatible_http_503",
        "openai_compatible_http_504",
        "openai_compatible_connection_or_timeout",
        "generation_deadline_exceeded",
    }
)
_DEFAULT_ALEMBIC_HEAD = "0029_f1_runtime_lock_helpers"
_REASON_TOKEN = re.compile(r"^[a-zA-Z0-9_.:-]{1,128}$")


class HostConfigError(ValueError):
    """A safe host configuration or operational failure with a stable reason."""

    def __init__(self, reason: str) -> None:
        safe_reason = reason if _REASON_TOKEN.fullmatch(reason) else "host_error"
        super().__init__(safe_reason)
        self.reason = safe_reason


class HostRuntimeSession(Session):
    """Session hook required for watch_runtime's audited row-lock helpers."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.info["watch_runtime_lock_helpers"] = True


@dataclass(frozen=True)
class HostRetryPolicy:
    max_retries_per_task: int = 1
    retry_delay_seconds: float = 0.0
    retryable_update_thread_reasons: frozenset[str] = (
        DEFAULT_RETRYABLE_UPDATE_THREAD_REASONS
    )
    retry_invalid_model_output: bool = False
    retry_backoff_factor: float = 1.0
    max_retry_delay_seconds: float = 30.0

    def __post_init__(self) -> None:
        if type(self.retry_invalid_model_output) is not bool:
            raise HostConfigError("retry_policy_invalid_output_flag_invalid")
        if (
            type(self.max_retries_per_task) is not int
            or not 0 <= self.max_retries_per_task <= 2
        ):
            raise HostConfigError("retry_policy_max_retries_invalid")
        delay = self.retry_delay_seconds
        if (
            isinstance(delay, bool)
            or not isinstance(delay, (int, float))
            or not math.isfinite(delay)
            or not 0.0 <= delay <= 30.0
        ):
            raise HostConfigError("retry_policy_delay_invalid")
        factor = self.retry_backoff_factor
        if isinstance(factor, bool) or not isinstance(factor, (int, float)):
            raise HostConfigError("retry_policy_backoff_factor_invalid")
        try:
            factor_value = float(factor)
        except (TypeError, ValueError, OverflowError):
            raise HostConfigError("retry_policy_backoff_factor_invalid") from None
        if not math.isfinite(factor_value) or not 1.0 <= factor_value <= 8.0:
            raise HostConfigError("retry_policy_backoff_factor_invalid")

        max_delay = self.max_retry_delay_seconds
        if isinstance(max_delay, bool) or not isinstance(max_delay, (int, float)):
            raise HostConfigError("retry_policy_max_delay_invalid")
        try:
            max_delay_value = float(max_delay)
        except (TypeError, ValueError, OverflowError):
            raise HostConfigError("retry_policy_max_delay_invalid") from None
        if (
            not math.isfinite(max_delay_value)
            or not 0.0 <= max_delay_value <= 120.0
            or max_delay_value < float(delay)
        ):
            raise HostConfigError("retry_policy_max_delay_invalid")

        reasons = self.retryable_update_thread_reasons
        if (
            not isinstance(reasons, frozenset)
            or any(
                not isinstance(reason, str)
                or not _REASON_TOKEN.fullmatch(reason)
                for reason in reasons
            )
        ):
            raise HostConfigError("retry_policy_reasons_invalid")
        object.__setattr__(self, "retry_delay_seconds", float(delay))
        object.__setattr__(self, "retry_backoff_factor", factor_value)
        object.__setattr__(self, "max_retry_delay_seconds", max_delay_value)


@dataclass(frozen=True)
class HostConfig:
    runtime_database_url: str = field(repr=False)
    snapshot_dir: Path
    embedding_base_url: str | None = field(default=None, repr=False)
    embedding_model: str | None = None
    embedding_revision: str | None = None
    embedding_space_key: str | None = None
    embedding_dimensions: int = 1024
    embedding_configuration: str = "openai-embeddings-v1"
    embedding_timeout_seconds: float = 180.0
    enable_team_experience_playbook: bool = True
    llm_base_url: str | None = field(default=None, repr=False)
    llm_model: str | None = None
    llm_api_key: str | None = field(default=None, repr=False)
    llm_input_rate: Decimal | None = None
    llm_output_rate: Decimal | None = None
    llm_pricing_revision: str | None = None
    llm_context_window: int = 128_000
    llm_max_output_tokens: int = 4_096
    llm_timeout_seconds: float = 120.0
    llm_response_format_json_object: bool = False
    retry_invalid_model_output: bool = False

    @classmethod
    def from_environ(
        cls, environ: Mapping[str, str]
    ) -> HostConfig:
        database_url = environ.get("WATCH_RUNTIME_DATABASE_URL")
        if not isinstance(database_url, str) or not database_url.strip():
            raise HostConfigError("runtime_database_url_required")
        try:
            parsed = make_url(database_url.strip())
        except Exception:
            raise HostConfigError("runtime_database_url_invalid") from None
        if parsed.get_backend_name() != "postgresql":
            raise HostConfigError("runtime_database_url_must_be_postgresql")
        if not parsed.database:
            raise HostConfigError("runtime_database_name_required")

        snapshot_raw = environ.get("WATCH_SNAPSHOT_DIR")
        if not isinstance(snapshot_raw, str) or not snapshot_raw.strip():
            raise HostConfigError("snapshot_dir_required")
        snapshot_dir = Path(snapshot_raw.strip()).expanduser()

        embedding_values = {
            key: environ.get(key)
            for key in (
                "WATCH_EMBEDDING_BASE_URL",
                "WATCH_EMBEDDING_MODEL",
                "WATCH_EMBEDDING_REVISION",
                "WATCH_EMBEDDING_SPACE_KEY",
                "WATCH_EMBEDDING_DIMENSIONS",
                "WATCH_EMBEDDING_CONFIGURATION",
                "WATCH_EMBEDDING_TIMEOUT_SECONDS",
            )
        }
        embedding_configured = any(
            isinstance(value, str) and value.strip()
            for value in embedding_values.values()
        )
        embedding_base_url = _optional_text(
            embedding_values["WATCH_EMBEDDING_BASE_URL"]
        )
        embedding_model = _optional_text(embedding_values["WATCH_EMBEDDING_MODEL"])
        embedding_revision = _optional_text(
            embedding_values["WATCH_EMBEDDING_REVISION"]
        )
        embedding_space_key = _optional_text(
            embedding_values["WATCH_EMBEDDING_SPACE_KEY"]
        )
        if embedding_space_key is not None and not re.fullmatch(
            r"sha256:[0-9a-f]{64}", embedding_space_key
        ):
            raise HostConfigError("embedding_space_key_invalid")
        embedding_configuration = (
            _optional_text(embedding_values["WATCH_EMBEDDING_CONFIGURATION"])
            or "openai-embeddings-v1"
        )
        embedding_dimensions = _parse_int(
            embedding_values["WATCH_EMBEDDING_DIMENSIONS"],
            default=1024,
            reason="embedding_dimensions_invalid",
        )
        embedding_timeout = _parse_float(
            embedding_values["WATCH_EMBEDDING_TIMEOUT_SECONDS"],
            default=180.0,
            reason="embedding_timeout_invalid",
            lower_exclusive=0.0,
            upper_inclusive=600.0,
        )
        if embedding_configured and (
            embedding_base_url is None or embedding_model is None
        ):
            raise HostConfigError("embedding_base_url_and_model_required")
        if embedding_configured and embedding_revision is None:
            raise HostConfigError("embedding_revision_required")
        if embedding_dimensions < 1:
            raise HostConfigError("embedding_dimensions_invalid")

        enable_team_experience_playbook = _parse_bool(
            environ.get("WATCH_ENABLE_TEAM_EXPERIENCE_PLAYBOOK"),
            default=True,
            reason="enable_team_experience_playbook_invalid",
        )
        llm_response_format_json_object = _parse_bool(
            environ.get("WATCH_LLM_RESPONSE_FORMAT_JSON_OBJECT"),
            default=False,
            reason="llm_response_format_json_object_invalid",
        )
        retry_invalid_model_output = _parse_bool(
            environ.get("WATCH_RETRY_INVALID_MODEL_OUTPUT"),
            default=False,
            reason="retry_invalid_model_output_invalid",
        )

        llm_values = {
            key: environ.get(key)
            for key in (
                "WATCH_LLM_BASE_URL",
                "WATCH_LLM_MODEL",
                "WATCH_LLM_API_KEY",
                "WATCH_LLM_INPUT_RATE",
                "WATCH_LLM_OUTPUT_RATE",
                "WATCH_LLM_PRICING_REVISION",
                "WATCH_LLM_CONTEXT_WINDOW",
                "WATCH_LLM_MAX_OUTPUT_TOKENS",
                "WATCH_LLM_TIMEOUT_SECONDS",
            )
        }
        llm_configured = any(
            isinstance(value, str) and value.strip()
            for value in llm_values.values()
        )
        llm_base_url = _optional_text(llm_values["WATCH_LLM_BASE_URL"])
        llm_model = _optional_text(llm_values["WATCH_LLM_MODEL"])
        llm_api_key = _optional_text(llm_values["WATCH_LLM_API_KEY"])
        llm_pricing_revision = _optional_text(
            llm_values["WATCH_LLM_PRICING_REVISION"]
        )
        if llm_configured and not all(
            (llm_base_url, llm_model, llm_api_key, llm_pricing_revision)
        ):
            raise HostConfigError("llm_configuration_incomplete")
        try:
            llm_input_rate = _parse_decimal(
                llm_values["WATCH_LLM_INPUT_RATE"],
                required=llm_configured,
                reason="llm_input_rate_invalid",
            )
            llm_output_rate = _parse_decimal(
                llm_values["WATCH_LLM_OUTPUT_RATE"],
                required=llm_configured,
                reason="llm_output_rate_invalid",
            )
        except HostConfigError:
            raise
        llm_context_window = _parse_int(
            llm_values["WATCH_LLM_CONTEXT_WINDOW"],
            default=128_000,
            reason="llm_context_window_invalid",
        )
        llm_max_output = _parse_int(
            llm_values["WATCH_LLM_MAX_OUTPUT_TOKENS"],
            default=4_096,
            reason="llm_max_output_tokens_invalid",
        )
        llm_timeout = _parse_float(
            llm_values["WATCH_LLM_TIMEOUT_SECONDS"],
            default=120.0,
            reason="llm_timeout_invalid",
            lower_exclusive=0.0,
            upper_inclusive=600.0,
        )
        if llm_input_rate is not None and llm_input_rate <= 0:
            raise HostConfigError("llm_input_rate_invalid")
        if llm_output_rate is not None and llm_output_rate <= 0:
            raise HostConfigError("llm_output_rate_invalid")

        return cls(
            runtime_database_url=database_url.strip(),
            snapshot_dir=snapshot_dir,
            embedding_base_url=embedding_base_url,
            embedding_model=embedding_model,
            embedding_revision=embedding_revision,
            embedding_space_key=embedding_space_key,
            embedding_dimensions=embedding_dimensions,
            embedding_configuration=embedding_configuration,
            embedding_timeout_seconds=embedding_timeout,
            enable_team_experience_playbook=enable_team_experience_playbook,
            llm_base_url=llm_base_url,
            llm_model=llm_model,
            llm_api_key=llm_api_key,
            llm_input_rate=llm_input_rate,
            llm_output_rate=llm_output_rate,
            llm_pricing_revision=llm_pricing_revision,
            llm_context_window=llm_context_window,
            llm_max_output_tokens=llm_max_output,
            llm_timeout_seconds=llm_timeout,
            llm_response_format_json_object=llm_response_format_json_object,
            retry_invalid_model_output=retry_invalid_model_output,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot_dir": str(self.snapshot_dir),
            "embedding_configured": self.embedding_base_url is not None,
            "embedding_model": self.embedding_model,
            "embedding_revision": self.embedding_revision,
            "embedding_space_key": self.embedding_space_key,
            "embedding_dimensions": self.embedding_dimensions,
            "embedding_configuration": self.embedding_configuration,
            "embedding_timeout_seconds": self.embedding_timeout_seconds,
            "enable_team_experience_playbook": self.enable_team_experience_playbook,
            "llm_configured": self.llm_base_url is not None,
            "llm_model": self.llm_model,
            "llm_input_rate": (
                str(self.llm_input_rate) if self.llm_input_rate is not None else None
            ),
            "llm_output_rate": (
                str(self.llm_output_rate) if self.llm_output_rate is not None else None
            ),
            "llm_pricing_revision": self.llm_pricing_revision,
            "llm_context_window": self.llm_context_window,
            "llm_max_output_tokens": self.llm_max_output_tokens,
            "llm_timeout_seconds": self.llm_timeout_seconds,
            "llm_response_format_json_object": self.llm_response_format_json_object,
            "retry_invalid_model_output": self.retry_invalid_model_output,
        }


@dataclass(frozen=True)
class AttemptExecutionRecord:
    attempt_number: int
    task_type: str
    outcome: str
    retryable: bool
    failure_reason: str | None
    diagnostic_category: str | None
    diagnostic_detail: str | None
    charge_status: str | None
    charge_reserved_usd: float | None
    charge_accounted_usd: float | None
    elapsed_ms: int

    def to_dict(self) -> dict[str, Any]:
        return _jsonable(asdict(self))


@dataclass(frozen=True)
class TaskExecutionRecord:
    task_id: UUID
    task_type: str | None
    action: str
    initial_status: str | None
    final_status: str | None
    attempts_run: int
    attempt_history: tuple[AttemptExecutionRecord, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": str(self.task_id),
            "task_type": self.task_type,
            "action": self.action,
            "initial_status": self.initial_status,
            "final_status": self.final_status,
            "attempts_run": self.attempts_run,
            "attempt_history": [entry.to_dict() for entry in self.attempt_history],
        }


@dataclass(frozen=True)
class RunPendingReport:
    scanned_count: int
    executed_count: int
    done_count: int
    pending_count: int
    failed_count: int
    skipped_count: int
    max_tasks: int
    results: tuple[TaskExecutionRecord, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "scanned_count": self.scanned_count,
            "executed_count": self.executed_count,
            "done_count": self.done_count,
            "pending_count": self.pending_count,
            "failed_count": self.failed_count,
            "skipped_count": self.skipped_count,
            "max_tasks": self.max_tasks,
            "results": [entry.to_dict() for entry in self.results],
        }


class WatchHost:
    """Thin composition root: workers/dispatcher/runtime retain write authority."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        snapshot_store: SnapshotStore,
        task_runtime: TaskRuntime,
        dispatcher: Any | None = None,
        update_thread_worker: Any | None = None,
        synthesis_retriever: Any | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        expected_alembic_head: str = _DEFAULT_ALEMBIC_HEAD,
        snapshot_dir: Path | None = None,
        engine: Any | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._snapshot_store = snapshot_store
        self._task_runtime = task_runtime
        self._dispatcher = dispatcher
        self._update_thread_worker = update_thread_worker
        self._synthesis_retriever = synthesis_retriever
        self._sleep_fn = sleep_fn
        self._expected_alembic_head = expected_alembic_head
        self._snapshot_dir = snapshot_dir or getattr(snapshot_store, "_root", None)
        self._engine = engine

    @classmethod
    def from_config(cls, config: HostConfig) -> WatchHost:
        if not isinstance(config, HostConfig):
            raise HostConfigError("host_config_invalid")
        engine = None
        try:
            runtime_url = make_url(config.runtime_database_url)
            if runtime_url.drivername == "postgresql":
                runtime_url = runtime_url.set(drivername="postgresql+psycopg")
            engine = create_engine(runtime_url, pool_pre_ping=True)
            session_factory = cast(
                sessionmaker[Session],
                sessionmaker(
                    bind=engine,
                    class_=HostRuntimeSession,
                    expire_on_commit=False,
                ),
            )
            snapshot_store = SnapshotStore(config.snapshot_dir)
            runtime = TaskRuntime(session_factory, snapshot_store)
            dispatcher = TaskDispatcher(
                session_factory,
                snapshot_store,
                RestrictedFetcher(),
                runtime=runtime,
                triage_expected_embedding_space_key=config.embedding_space_key,
            )

            embedding_provider = None
            hybrid_retriever = None
            synthesis_retriever = None
            if config.embedding_base_url is not None:
                if config.embedding_model is None or config.embedding_revision is None:
                    raise HostConfigError("embedding_configuration_incomplete")
                embedding_provider = OpenAICompatibleEmbeddingProvider(
                    base_url=config.embedding_base_url,
                    model=config.embedding_model or "",
                    dimensions=config.embedding_dimensions,
                    timeout_seconds=config.embedding_timeout_seconds,
                    batch_size=8,
                    configuration=config.embedding_configuration,
                    revision=config.embedding_revision,
                    ready_timeout_seconds=config.embedding_timeout_seconds,
                    retry_attempts=1,
                )
                hybrid_retriever = HybridKnowledgeRetriever(
                    session_factory, snapshot_store, embedding_provider
                )
                synthesis_retriever = GroundedSynthesisRetriever(
                    session_factory, snapshot_store, hybrid_retriever
                )

            update_thread_worker = None
            if config.llm_base_url is not None:
                if (
                    config.llm_model is None
                    or config.llm_api_key is None
                    or config.llm_input_rate is None
                    or config.llm_output_rate is None
                    or config.llm_pricing_revision is None
                ):
                    raise HostConfigError("llm_configuration_incomplete")
                generation_config = OpenAICompatibleGenerationConfig(
                    base_url=config.llm_base_url,
                    model=config.llm_model,
                    api_key=config.llm_api_key,
                    input_usd_per_million_tokens=config.llm_input_rate,
                    output_usd_per_million_tokens=config.llm_output_rate,
                    pricing_revision=config.llm_pricing_revision,
                    context_window_tokens=config.llm_context_window,
                    max_output_tokens=config.llm_max_output_tokens,
                    timeout_seconds=config.llm_timeout_seconds,
                    response_format_json_object=config.llm_response_format_json_object,
                )
                provider = OpenAICompatibleGenerationProvider(generation_config)
                rate_card = AuthorizedUpdateThreadRateCard.from_config(
                    generation_config
                )
                cost_service = TaskGenerationCostService(
                    session_factory,
                    update_thread_rate_cards=(rate_card,),
                )
                context_assembler = UpdateThreadContextAssembler(
                    session_factory,
                    snapshot_store,
                    context_version="v2",
                    team_experience_retriever=(
                        hybrid_retriever
                        if config.enable_team_experience_playbook
                        else None
                    ),
                )
                update_thread_worker = UpdateThreadWorker(
                    session_factory,
                    snapshot_store,
                    provider,
                    runtime=runtime,
                    context_assembler=context_assembler,
                    cost_service=cost_service,
                    retry_invalid_model_output=config.retry_invalid_model_output,
                )

            return cls(
                session_factory=session_factory,
                snapshot_store=snapshot_store,
                task_runtime=runtime,
                dispatcher=dispatcher,
                update_thread_worker=update_thread_worker,
                synthesis_retriever=synthesis_retriever,
                expected_alembic_head=_DEFAULT_ALEMBIC_HEAD,
                snapshot_dir=config.snapshot_dir,
                engine=engine,
            )
        except HostConfigError:
            if engine is not None:
                engine.dispose()
            raise
        except Exception as error:
            if engine is not None:
                engine.dispose()
            raise HostConfigError(_exception_reason(error)) from None

    def close(self) -> None:
        if self._engine is not None:
            self._engine.dispose()

    def check_env(
        self, *, verify_least_privilege: bool = False
    ) -> dict[str, Any]:
        if type(verify_least_privilege) is not bool:
            raise HostConfigError("verify_least_privilege_invalid")
        bind = self._database_bind()
        try:
            with bind.connect() as connection:
                identity = connection.execute(
                    text(
                        """
                        SELECT current_user, roles.rolsuper
                        FROM pg_roles AS roles
                        WHERE roles.rolname = current_user
                        """
                    )
                ).one()
                current_user, is_superuser = identity
                versions = list(
                    connection.scalars(text("SELECT version_num FROM alembic_version"))
                )
                schema_exists = bool(
                    connection.scalar(
                        text(
                            """
                            SELECT EXISTS (
                                SELECT 1 FROM pg_catalog.pg_namespace
                                WHERE nspname = 'watch_runtime_locks'
                            )
                            """
                        )
                    )
                )
            if len(versions) != 1 or versions[0] != self._expected_alembic_head:
                raise HostConfigError("alembic_head_mismatch")
            if not schema_exists:
                raise HostConfigError("runtime_lock_schema_missing")
            snapshot_exists = bool(
                self._snapshot_dir is not None and Path(self._snapshot_dir).exists()
            )
            if not snapshot_exists:
                raise HostConfigError("snapshot_dir_missing")

            checks: dict[str, Any] = {
                "database_connected": True,
                "current_user": current_user,
                "rolsuper": bool(is_superuser),
                "alembic_version": versions[0],
                "runtime_lock_schema_exists": schema_exists,
                "snapshot_dir_exists": snapshot_exists,
            }
            if verify_least_privilege:
                if is_superuser is not False:
                    raise HostConfigError("runtime_role_must_not_be_superuser")
                negative_checks = self._least_privilege_checks(bind)
                if not all(value == "denied" for value in negative_checks.values()):
                    raise HostConfigError("least_privilege_check_unexpectedly_allowed")
                checks["least_privilege"] = {
                    "passed": True,
                    "denied": len(negative_checks),
                    "total": len(negative_checks),
                    "checks": negative_checks,
                }
            checks["ok"] = True
            return checks
        except HostConfigError:
            raise
        except Exception as error:
            raise HostConfigError(_exception_reason(error)) from None

    def recover(self) -> dict[str, Any]:
        recoverer = (
            self._dispatcher
            if self._dispatcher is not None
            else self._task_runtime
        )
        try:
            result = recoverer.recover_interrupted()
        except Exception as error:
            raise HostConfigError(_exception_reason(error)) from None
        return {"ok": True, "recovery": _jsonable(result)}

    def run_task(
        self,
        task_id: UUID,
        *,
        retry_policy: HostRetryPolicy | None = None,
    ) -> TaskExecutionRecord:
        if not isinstance(task_id, UUID):
            raise HostConfigError("task_id_invalid")
        policy = retry_policy or HostRetryPolicy()
        initial = self._read_task(task_id)
        if initial is None:
            return TaskExecutionRecord(
                task_id, None, "task_not_found", None, None, 0, ()
            )
        task_type, initial_status, initial_attempts, _ = initial
        if initial_status == "done":
            return TaskExecutionRecord(
                task_id, task_type, "skipped_already_done", initial_status,
                initial_status, 0, ()
            )
        if initial_status == "failed":
            return TaskExecutionRecord(
                task_id, task_type, "skipped_terminal_failed", initial_status,
                initial_status, 0, ()
            )
        if initial_status != "pending":
            return TaskExecutionRecord(
                task_id, task_type, "skipped_not_eligible", initial_status,
                initial_status, 0, ()
            )

        selected_update_thread_worker = self._update_thread_worker
        selected_dispatcher = self._dispatcher
        if task_type == "update_thread":
            if selected_update_thread_worker is None:
                return TaskExecutionRecord(
                    task_id, task_type, "unsupported_task_type", initial_status,
                    initial_status, 0, ()
                )
        elif task_type not in {"ingest_source", "triage_signal", "apply_decay"}:
            return TaskExecutionRecord(
                task_id, task_type, "unsupported_task_type", initial_status,
                initial_status, 0, ()
            )
        elif selected_dispatcher is None:
            return TaskExecutionRecord(
                task_id, task_type, "unsupported_task_type", initial_status,
                initial_status, 0, ()
            )

        history: list[AttemptExecutionRecord] = []
        attempts_run = 0
        final_status: str | None = initial_status
        while True:
            attempts_run += 1
            started = time.perf_counter()
            dispatch_status: str | None = None
            reason: str | None = None
            attempt_number = initial_attempts + attempts_run
            try:
                if task_type == "update_thread":
                    if selected_update_thread_worker is None:
                        raise HostConfigError("update_thread_worker_unconfigured")
                    worker_result = selected_update_thread_worker.run(task_id)
                    attempt_number = _safe_int(
                        getattr(worker_result, "attempt", None),
                        default=attempt_number,
                    )
                    dispatch_status = "done"
                else:
                    if selected_dispatcher is None:
                        raise HostConfigError("task_dispatcher_unconfigured")
                    dispatch_result = selected_dispatcher.dispatch(task_id)
                    attempt_number = _safe_int(
                        getattr(dispatch_result, "attempt", None),
                        default=attempt_number,
                    )
                    dispatch_status = getattr(dispatch_result, "status", None)
                    if dispatch_status not in {"done", "pending", "failed", "stopped"}:
                        raise HostConfigError("dispatcher_result_invalid")
            except Exception as error:
                reason = _exception_reason(error)

            task_state = self._read_task_full(task_id)
            if task_state is None:
                final_status = None
                history.append(
                    self._attempt_record(
                        attempt_number, task_type, "error", False,
                        reason or "task_disappeared", None, None, None, None,
                        None, started,
                    )
                )
                break
            final_status = task_state["status"]
            attempt_number = task_state["attempt_count"] or attempt_number
            durable = self._read_attempt_evidence(task_id, attempt_number)
            retry_pair = durable["retry_pair"]
            failure_reason = durable["failure_reason"] or reason
            diagnostic_category = durable["diagnostic_category"]
            diagnostic_detail = durable["diagnostic_detail"]
            charge = durable["charge"]

            if final_status == "done":
                outcome = "done"
            elif final_status in {"failed", "stopped"}:
                outcome = "failed"
            elif final_status == "pending" and retry_pair:
                outcome = "pending_retry_scheduled"
            else:
                outcome = "error"

            history.append(
                self._attempt_record(
                    attempt_number,
                    task_type,
                    outcome,
                    retry_pair,
                    failure_reason,
                    diagnostic_category,
                    diagnostic_detail,
                    charge.get("status"),
                    _decimal_float(charge.get("reserved_cost_usd")),
                    _decimal_float(charge.get("accounted_cost_usd")),
                    started,
                )
            )

            can_retry = (
                retry_pair
                and final_status == "pending"
                and task_state["attempt_count"] < task_state["max_attempts"]
                and attempts_run <= policy.max_retries_per_task
            )
            if task_type == "update_thread":
                if failure_reason == "update_thread_model_output_invalid":
                    can_retry = (
                        can_retry
                        and policy.retry_invalid_model_output
                        and failure_reason != "task_generation_budget_exhausted"
                        and diagnostic_category
                        in RETRYABLE_MODEL_OUTPUT_CATEGORIES
                    )
                else:
                    can_retry = (
                        can_retry
                        and failure_reason
                        in policy.retryable_update_thread_reasons
                        and failure_reason != "task_generation_budget_exhausted"
                    )
            else:
                can_retry = can_retry and dispatch_status == "pending"

            if not can_retry:
                break
            delay = min(
                policy.max_retry_delay_seconds,
                policy.retry_delay_seconds
                * (policy.retry_backoff_factor ** (attempts_run - 1)),
            )
            if delay > 0:
                self._sleep_fn(delay)

        return TaskExecutionRecord(
            task_id=task_id,
            task_type=task_type,
            action="executed",
            initial_status=initial_status,
            final_status=final_status,
            attempts_run=attempts_run,
            attempt_history=tuple(history),
        )

    def run_pending(
        self,
        *,
        max_tasks: int = 10,
        task_types: Collection[str] | None = None,
        retry_policy: HostRetryPolicy | None = None,
    ) -> RunPendingReport:
        if type(max_tasks) is not int or not 1 <= max_tasks <= 100:
            raise HostConfigError("max_tasks_invalid")
        if task_types is not None:
            if any(
                not isinstance(value, str) or not value.strip()
                for value in task_types
            ):
                raise HostConfigError("task_types_invalid")
            selected_types = tuple(sorted(set(task_types)))
        else:
            selected_types = None
        statement = (
            select(Task.id)
            .where(Task.status == "pending")
            .order_by(Task.created_at, Task.id)
            .limit(max_tasks)
        )
        if selected_types is not None:
            statement = statement.where(Task.task_type.in_(selected_types))
        with self._session_factory() as session:
            task_ids = tuple(session.scalars(statement))
        results = tuple(
            self.run_task(task_id, retry_policy=retry_policy)
            for task_id in task_ids
        )
        return RunPendingReport(
            scanned_count=len(task_ids),
            executed_count=sum(result.action == "executed" for result in results),
            done_count=sum(result.final_status == "done" for result in results),
            pending_count=sum(result.final_status == "pending" for result in results),
            failed_count=sum(result.final_status == "failed" for result in results),
            skipped_count=sum(result.action != "executed" for result in results),
            max_tasks=max_tasks,
            results=results,
        )

    def query_thread(
        self,
        *,
        team_id: UUID,
        thread_id: UUID,
        query: str,
        budget: SynthesisRetrievalBudget | None = None,
        expected_relevant_signal_ids: Collection[UUID] | None = None,
        focus_signal_ids: Collection[UUID] | None = None,
    ) -> dict[str, Any]:
        if self._synthesis_retriever is None:
            raise HostConfigError("synthesis_retriever_unconfigured")
        active_budget = budget if budget is not None else SynthesisRetrievalBudget()
        try:
            packet = self._synthesis_retriever.retrieve(
                team_id=team_id,
                thread_id=thread_id,
                query=query,
                budget=active_budget,
                focus_signal_ids=focus_signal_ids,
            )
        except Exception as error:
            raise HostConfigError(_exception_reason(error)) from None
        if not hasattr(packet, "to_dict") or not hasattr(packet, "retrieval_manifest"):
            raise HostConfigError("synthesis_packet_invalid")
        payload = packet.to_dict()
        if expected_relevant_signal_ids is not None:
            audit = evaluate_retrieval_audit(
                packet.retrieval_manifest, expected_relevant_signal_ids
            )
            payload["retrieval_audit"] = audit.to_dict()
        return payload

    def _database_bind(self) -> Any:
        if self._engine is not None:
            return self._engine
        kw = getattr(self._session_factory, "kw", {})
        bind = kw.get("bind") if isinstance(kw, dict) else None
        if bind is not None:
            return bind
        with self._session_factory() as session:
            return session.get_bind()

    def _least_privilege_checks(self, bind: Any) -> dict[str, str]:
        statements = {
            "direct_signal_for_update": (
                "SELECT id FROM public.signals WHERE false FOR UPDATE"
            ),
            "direct_signal_update": (
                "UPDATE public.signals SET content_hash = content_hash WHERE false"
            ),
            "direct_event_update": (
                "UPDATE public.events SET type = type WHERE false"
            ),
            "direct_team_domain_update": (
                "UPDATE public.teams SET domain = domain WHERE false"
            ),
            "direct_event_delete": "DELETE FROM public.events WHERE false",
            "set_role_owner": "SET ROLE watch_owner",
        }
        results: dict[str, str] = {}
        for name, statement in statements.items():
            with bind.connect() as connection:
                try:
                    connection.exec_driver_sql(statement)
                except DBAPIError as error:
                    connection.rollback()
                    sqlstate = getattr(getattr(error, "orig", None), "sqlstate", None)
                    if sqlstate != "42501":
                        raise HostConfigError("least_privilege_check_failed") from None
                    results[name] = "denied"
                else:
                    connection.rollback()
                    results[name] = "allowed"
        return results

    def _read_task(self, task_id: UUID) -> tuple[str, str, int, int] | None:
        state = self._read_task_full(task_id)
        if state is None:
            return None
        return (
            state["task_type"],
            state["status"],
            state["attempt_count"],
            state["max_attempts"],
        )

    def _read_task_full(self, task_id: UUID) -> dict[str, Any] | None:
        with self._session_factory() as session:
            task = session.get(Task, task_id)
            if task is None:
                return None
            return {
                "task_type": task.task_type,
                "status": task.status,
                "attempt_count": task.attempt_count,
                "max_attempts": task.max_attempts,
                "created_at": task.created_at,
            }

    def _read_attempt_evidence(self, task_id: UUID, attempt: int) -> dict[str, Any]:
        with self._session_factory() as session:
            events = list(
                session.scalars(
                    select(Event)
                    .where(
                        Event.task_id == task_id,
                        Event.type.in_(
                            (
                                "task_attempt_failed",
                                "task_retry_scheduled",
                                "task_failed",
                                "update_thread_output_rejected",
                            )
                        ),
                    )
                    .order_by(Event.created_at.desc(), Event.id.desc())
                )
            )
            charges = list(
                session.scalars(
                    select(TaskGenerationCharge)
                    .where(
                        TaskGenerationCharge.task_id == task_id,
                        TaskGenerationCharge.attempt_count == attempt,
                    )
                    .order_by(
                        TaskGenerationCharge.created_at.desc(),
                        TaskGenerationCharge.id.desc(),
                    )
                    .limit(1)
                )
            )

        def payload_attempt(event: Event) -> int | None:
            payload = event.payload if isinstance(event.payload, dict) else {}
            value = payload.get("attempt_count", payload.get("attempt"))
            return value if type(value) is int else None

        attempt_failed = next(
            (
                event for event in events
                if event.type == "task_attempt_failed"
                and payload_attempt(event) == attempt
            ),
            None,
        )
        retry_scheduled = next(
            (
                event for event in events
                if event.type == "task_retry_scheduled"
                and payload_attempt(event) == attempt
            ),
            None,
        )
        failed_payload = (
            attempt_failed.payload
            if attempt_failed is not None and isinstance(attempt_failed.payload, dict)
            else {}
        )
        scheduled_payload = (
            retry_scheduled.payload
            if retry_scheduled is not None and isinstance(retry_scheduled.payload, dict)
            else {}
        )
        failure_reason = failed_payload.get("failure_reason")
        retry_pair = (
            attempt_failed is not None
            and retry_scheduled is not None
            and failed_payload.get("to_status") == "pending"
            and failed_payload.get("result_category") == "retryable_failure"
            and isinstance(failure_reason, str)
            and scheduled_payload.get("to_status") == "pending"
            and scheduled_payload.get("result_category") == "retryable_failure"
            and scheduled_payload.get("failure_reason") == failure_reason
        )

        terminal_payload = next(
            (
                event.payload
                for event in events
                if event.type == "task_failed"
                and payload_attempt(event) == attempt
                and isinstance(event.payload, dict)
            ),
            {},
        )
        if not isinstance(failure_reason, str):
            failure_reason = terminal_payload.get("failure_reason")
        diagnostic_category = None
        diagnostic_detail = None
        rejected = next(
            (
                event.payload
                for event in events
                if event.type == "update_thread_output_rejected"
                and payload_attempt(event) == attempt
                and isinstance(event.payload, dict)
            ),
            None,
        )
        if isinstance(rejected, dict):
            diagnostic = rejected.get("diagnostic")
            if isinstance(diagnostic, dict):
                diagnostic_category = _safe_token(diagnostic.get("category"))
                diagnostic_detail = _safe_detail(diagnostic.get("detail"))
            diagnostic_category = diagnostic_category or _safe_token(
                rejected.get("category")
            ) or _safe_token(rejected.get("diagnostic_category"))
            diagnostic_detail = diagnostic_detail or _safe_detail(
                rejected.get("detail")
            )

        charge = charges[0] if charges else None
        if not isinstance(failure_reason, str) and charge is not None:
            failure_reason = charge.failure_reason
        return {
            "retry_pair": bool(retry_pair),
            "failure_reason": _safe_token(failure_reason),
            "diagnostic_category": diagnostic_category,
            "diagnostic_detail": diagnostic_detail,
            "charge": (
                {
                    "status": charge.status,
                    "reserved_cost_usd": charge.reserved_cost_usd,
                    "accounted_cost_usd": charge.accounted_cost_usd,
                    "failure_reason": charge.failure_reason,
                }
                if charge is not None
                else {}
            ),
        }

    @staticmethod
    def _attempt_record(
        attempt: int,
        task_type: str,
        outcome: str,
        retryable: bool,
        failure_reason: str | None,
        diagnostic_category: str | None,
        diagnostic_detail: str | None,
        charge_status: str | None,
        charge_reserved_usd: float | None,
        charge_accounted_usd: float | None,
        started: float,
    ) -> AttemptExecutionRecord:
        return AttemptExecutionRecord(
            attempt_number=attempt,
            task_type=task_type,
            outcome=outcome,
            retryable=retryable,
            failure_reason=failure_reason,
            diagnostic_category=diagnostic_category,
            diagnostic_detail=diagnostic_detail,
            charge_status=charge_status,
            charge_reserved_usd=charge_reserved_usd,
            charge_accounted_usd=charge_accounted_usd,
            elapsed_ms=max(0, int((time.perf_counter() - started) * 1000)),
        )


def _parse_bool(value: object, *, default: bool, reason: str) -> bool:
    if value is None:
        return default
    if isinstance(value, str):
        normalized = value.lower()
        if normalized == "true":
            return True
        if normalized == "false":
            return False
    raise HostConfigError(reason)


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise HostConfigError("environment_value_invalid")
    normalized = value.strip()
    return normalized or None


def _parse_int(value: object, *, default: int, reason: str) -> int:
    if value is None or value == "":
        return default
    try:
        parsed = int(value) if isinstance(value, str) else None
    except ValueError:
        parsed = None
    if parsed is None or str(parsed) != str(value).strip():
        raise HostConfigError(reason)
    return parsed


def _parse_float(
    value: object,
    *,
    default: float,
    reason: str,
    lower_exclusive: float,
    upper_inclusive: float,
) -> float:
    if value is None or value == "":
        return default
    try:
        parsed = float(value) if isinstance(value, str) else None
    except ValueError:
        parsed = None
    if (
        parsed is None
        or not math.isfinite(parsed)
        or not lower_exclusive < parsed <= upper_inclusive
    ):
        raise HostConfigError(reason)
    return parsed


def _parse_decimal(
    value: object, *, required: bool, reason: str
) -> Decimal | None:
    if value is None or value == "":
        if required:
            raise HostConfigError(reason)
        return None
    if not isinstance(value, str):
        raise HostConfigError(reason)
    try:
        parsed = Decimal(value.strip())
    except (InvalidOperation, ValueError):
        raise HostConfigError(reason) from None
    if not parsed.is_finite():
        raise HostConfigError(reason)
    return parsed


def _safe_token(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized if _REASON_TOKEN.fullmatch(normalized) else None


def _safe_detail(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = " ".join("".join(ch for ch in value if ch.isprintable()).split())
    return normalized[:200] or None


def _exception_reason(error: Exception) -> str:
    reason = getattr(error, "reason", None)
    if isinstance(reason, str) and _REASON_TOKEN.fullmatch(reason):
        return reason
    if isinstance(error, HostConfigError):
        return error.reason
    if isinstance(error, TaskNotFinalizable):
        reason = str(error)
        if _REASON_TOKEN.fullmatch(reason):
            return reason
    return "host_operation_failed"


def _safe_int(value: object, *, default: int) -> int:
    return value if type(value) is int and value > 0 else default


def _decimal_float(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (Decimal, int, float, str)):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


def _jsonable(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        return _jsonable(asdict(value))
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list, set, frozenset)):
        return [_jsonable(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        del message
        raise HostConfigError("cli_arguments_invalid")


def _build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(prog="watch-host")
    commands = parser.add_subparsers(dest="command", required=True)

    check = commands.add_parser("check-env")
    check.add_argument("--verify-least-privilege", action="store_true")

    commands.add_parser("recover")

    run_one = commands.add_parser("run-task")
    run_one.add_argument("--task-id", required=True)
    run_one.add_argument("--max-retries", type=int, default=1)
    run_one.add_argument("--retry-delay", type=float, default=0.0)
    run_one.add_argument("--retry-backoff", type=float, default=1.0)
    run_one.add_argument("--max-retry-delay", type=float, default=30.0)
    run_one.add_argument("--retry-invalid-output", action="store_true", default=False)

    pending = commands.add_parser("run-pending")
    pending.add_argument("--max-tasks", type=int, default=10)
    pending.add_argument("--task-type", action="append", default=None)
    pending.add_argument("--max-retries", type=int, default=1)
    pending.add_argument("--retry-delay", type=float, default=0.0)
    pending.add_argument("--retry-backoff", type=float, default=1.0)
    pending.add_argument("--max-retry-delay", type=float, default=30.0)
    pending.add_argument(
        "--retry-invalid-output", action="store_true", default=False
    )

    query = commands.add_parser("query-thread")
    query.add_argument("--team-id", required=True)
    query.add_argument("--thread-id", required=True)
    query.add_argument("--query", required=True)
    query.add_argument("--max-signals", type=int, default=6)
    query.add_argument("--max-total-excerpt-chars", type=int, default=12_000)
    query.add_argument("--max-chars-per-signal", type=int, default=2_500)
    query.add_argument("--no-matched-dispositions", action="store_true")
    query.add_argument(
        "--no-reviewed-update-threads", action="store_true", default=False
    )
    query.add_argument("--focus-signal-id", action="append", default=None)
    query.add_argument("--expected-signal-id", action="append", default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _build_parser().parse_args(argv)
        config = HostConfig.from_environ(os.environ)
        effective_retry_invalid = config.retry_invalid_model_output or bool(
            getattr(args, "retry_invalid_output", False)
        )
        if effective_retry_invalid != config.retry_invalid_model_output:
            config = replace(
                config, retry_invalid_model_output=effective_retry_invalid
            )
        host = WatchHost.from_config(config)
        try:
            if args.command == "check-env":
                result = {"ok": True, "result": host.check_env(
                    verify_least_privilege=args.verify_least_privilege
                )}
                exit_code = 0
            elif args.command == "recover":
                result = host.recover()
                exit_code = 0
            elif args.command == "run-task":
                task_id = UUID(args.task_id)
                record = host.run_task(
                    task_id,
                    retry_policy=HostRetryPolicy(
                        max_retries_per_task=args.max_retries,
                        retry_delay_seconds=args.retry_delay,
                        retry_invalid_model_output=effective_retry_invalid,
                        retry_backoff_factor=args.retry_backoff,
                        max_retry_delay_seconds=args.max_retry_delay,
                    ),
                )
                result = {"ok": True, "result": record.to_dict()}
                if record.final_status == "failed":
                    exit_code = 2
                elif record.action in {"task_not_found", "unsupported_task_type"}:
                    exit_code = 1
                elif (
                    record.final_status == "running"
                    or any(
                        attempt.outcome == "error"
                        for attempt in record.attempt_history
                    )
                ):
                    exit_code = 1
                else:
                    exit_code = 0
            elif args.command == "run-pending":
                report = host.run_pending(
                    max_tasks=args.max_tasks,
                    task_types=args.task_type,
                    retry_policy=HostRetryPolicy(
                        max_retries_per_task=args.max_retries,
                        retry_delay_seconds=args.retry_delay,
                        retry_invalid_model_output=effective_retry_invalid,
                        retry_backoff_factor=args.retry_backoff,
                        max_retry_delay_seconds=args.max_retry_delay,
                    ),
                )
                result = {"ok": True, "result": report.to_dict()}
                if report.failed_count > 0:
                    exit_code = 2
                elif any(
                    record.action == "executed"
                    and (
                        record.final_status == "running"
                        or any(
                            attempt.outcome == "error"
                            for attempt in record.attempt_history
                        )
                    )
                    for record in report.results
                ):
                    exit_code = 1
                else:
                    exit_code = 0
            else:
                expected_ids = (
                    tuple(UUID(value) for value in args.expected_signal_id)
                    if args.expected_signal_id
                    else None
                )
                budget = SynthesisRetrievalBudget(
                    max_signals=args.max_signals,
                    max_total_excerpt_chars=args.max_total_excerpt_chars,
                    max_chars_per_signal=args.max_chars_per_signal,
                    include_matched_dispositions=not args.no_matched_dispositions,
                    include_reviewed_update_threads=not args.no_reviewed_update_threads,
                )
                focus_ids = (
                    tuple(UUID(value) for value in args.focus_signal_id)
                    if args.focus_signal_id
                    else None
                )
                packet = host.query_thread(
                    team_id=UUID(args.team_id),
                    thread_id=UUID(args.thread_id),
                    query=args.query,
                    budget=budget,
                    expected_relevant_signal_ids=expected_ids,
                    focus_signal_ids=focus_ids,
                )
                result = {"ok": True, "result": packet}
                exit_code = 0
        finally:
            host.close()
    except HostConfigError as error:
        result = {"ok": False, "error": {"reason": error.reason}}
        exit_code = 1
    except (TypeError, ValueError):
        result = {"ok": False, "error": {"reason": "cli_argument_value_invalid"}}
        exit_code = 1
    except Exception as error:
        result = {"ok": False, "error": {"reason": _exception_reason(error)}}
        exit_code = 1
    print(json.dumps(_jsonable(result), ensure_ascii=False, sort_keys=True))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
