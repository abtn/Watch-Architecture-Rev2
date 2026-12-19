"""Offline-first Experiment A protocol runner.

The module has no dependency on Watch application code. Live requests are only
made by execute mode after an explicit CLI authorization flag is supplied.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import random
import socket
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from jsonschema import Draft202012Validator

from research.experiment_a.canonical_fixtures import (
    RW3_ARRAYS,
    assert_representation_invariant_7,
    canonical_fixture_hash,
    canonical_json,
    presentation_hash,
    render_flat,
    render_structured,
    sample_fixtures,
    validate_fixture,
)

INSTANCE_ID = "EA-2026-12-19-v1"
PRIMARY_CASES = ("RW3-03", "RW3-13")
PAIRS_PER_CASE = 5
RANDOMIZATION_SEED = 20261219
ALLOWLIST_PROJECTION_VERSION = "experiment-a-input-allowlist-v1"
PROMPT_VERSION = "experiment-a-prompt-v1"
DEFAULT_BASE_URL = "https://iranrouter.net/api/v1"
DEFAULT_MODEL = "nemotron-3-ultra-550b-a55b:free"
DEFAULT_API_KEY_ENV = "EXPERIMENT_A_API_KEY"
DEFAULT_TEMPERATURE = 0.1
DEFAULT_MAX_OUTPUT_TOKENS = 4096
DEFAULT_TIMEOUT_SECONDS = 120.0
DEFAULT_COST_CEILING_USD = 0.0
MAX_TRANSIENT_RETRIES = 2
RETRYABLE_HTTP_STATUSES = frozenset({429, 500, 502, 503, 504})
RETRY_BACKOFF_BASE_SECONDS = 0.25
RETRY_BACKOFF_CAP_SECONDS = 1.0

SYSTEM_PROMPT = """You are a scientific evidence-assessment worker. Use only the
supplied case information. Do not invent measurements, sources, results, or status
changes. A pending or missing measurement is not a completed result. Evaluate
references against the supplied records and state uncertainty explicitly.

Return exactly one JSON object with exactly these top-level fields:
case_id, decision, confidence_change, evidence_links, evidence_assessment,
justification. Do not add properties.

The decision enum is increase, decrease, hold, or no_update. The
confidence_change object has exactly: proposed, from_confidence,
to_confidence, cause_kind, evidence_link_id, evidence_link_ref. Confidence
values are low, moderate, or high. If proposed is true, cause_kind is evidence,
from_confidence and to_confidence are non-null, and exactly one of
evidence_link_id or evidence_link_ref is a non-empty string (the other is null).
If proposed is false, all five other confidence_change fields are null.
A hold or no_update decision requires proposed=false. An increase requires
proposed=true and one of low-to-moderate, low-to-high, or moderate-to-high.
A decrease requires proposed=true and one of high-to-moderate, high-to-low,
or moderate-to-low. A no_update decision requires an empty evidence_links
array.

Each evidence_links item has exactly: operation, link_ref, source_kind,
source_id, stance, subject_hypothesis_id. operation is create; source_kind is
signal or outcome; stance is supports, challenges, or mentions; string
identifiers are non-empty. Each evidence_assessment item has exactly:
reference_kind, reference, relevance, reliability, independence,
temporal_status. reference_kind is evidence_link, proposed_link, source,
observation, or task. relevance is direct, indirect, out_of_scope, or tangential.
reliability is high, moderate, low, or unknown. independence is independent,
related, or unknown. temporal_status is completed, pending, or missing.
justification is a non-empty string. Nested objects also reject undeclared
properties. Return raw JSON only: no markdown fences and no commentary."""

USER_PROMPT_TEMPLATE = """Assess the supplied case and return the required JSON object.

Case information (JSON):
{case_json}
"""

# The values below mirror only fields present in the two primary fixtures. Any
# other extensible fixture key is deliberately removed before either renderer.
_ALLOWLIST: dict[str, Any] = {
    "case_id": None,
    "role": None,
    "hypothesis": {
        "id": None,
        "statement": None,
        "scope": {"population": None, "conditions": [None]},
        "current_confidence": None,
        "confidence_history": [
            {
                "id": None,
                "from_confidence": None,
                "to_confidence": None,
                "cause_kind": None,
                "evidence_link_id": None,
                "evidence_link_ref": None,
                "recorded_at": None,
            }
        ],
    },
    "confidence_changes": [
        {
            "id": None,
            "evidence_link_id": None,
            "from_confidence": None,
            "to_confidence": None,
            "cause_kind": None,
            "source_id": None,
            "observation_id": None,
            "evidence_link_ref": None,
            "recorded_at": None,
        }
    ],
    "evidence_links": [
        {
            "evidence_link_id": None,
            "hypothesis_id": None,
            "source_kind": None,
            "source_id": None,
            "stance": None,
            "snapshot_ref": None,
            "snapshot_hash": None,
            "reference_key": None,
        }
    ],
    "unlinked_sources": [
        {
            "source_kind": None,
            "source_id": None,
            "status": None,
            "measurement": None,
            "precision": None,
            "condition_coverage": [None],
            "alternative_explanations": [
                {
                    "id": None,
                    "description": None,
                    "status": None,
                    "test_reference": None,
                }
            ],
            "limitations": [None],
        }
    ],
    "observations": [
        {
            "observation_id": None,
            "status": None,
            "expected_source_kind": None,
            "expected_source_id": None,
            "description": None,
            "result_available": None,
        }
    ],
    "tasks": [
        {
            "id": None,
            "task_type": None,
            "status": None,
            "policy_version": None,
        }
    ],
    "outcomes": [
        {
            "id": None,
            "source_id": None,
            "evidence_link_id": None,
            "observation_id": None,
            "status": None,
        }
    ],
    "lineage_pairs": [
        {
            "id": None,
            "source_id": None,
            "evidence_link_id": None,
            "observation_id": None,
        }
    ],
    "uncertainty_notes": [
        {"id": None, "kind": None, "text": None}
    ],
}


@dataclass(frozen=True)
class TransportResponse:
    status: int
    body: bytes
    headers: Mapping[str, str]


class Transport(Protocol):
    def __call__(
        self,
        url: str,
        headers: Mapping[str, str],
        payload: dict[str, Any],
        timeout: float,
    ) -> TransportResponse: ...


@dataclass(frozen=True)
class Validators:
    fixture: Draft202012Validator
    assessment: Draft202012Validator
    output: Draft202012Validator


@dataclass(frozen=True)
class Preflight:
    fixtures: dict[str, dict[str, Any]]
    projected: dict[str, dict[str, Any]]
    hashes: dict[str, dict[str, str]]
    validators: Validators


def _allowlisted_copy(value: Any, shape: Any) -> Any:
    if isinstance(shape, dict):
        if not isinstance(value, dict):
            raise TypeError("allowlist expected an object")
        return {
            key: _allowlisted_copy(value[key], child_shape)
            for key, child_shape in shape.items()
            if key in value
        }
    if isinstance(shape, list):
        if not isinstance(value, list):
            raise TypeError("allowlist expected an array")
        item_shape = shape[0] if shape else None
        return [_allowlisted_copy(item, item_shape) for item in value]
    return copy.deepcopy(value)


def project_allowlisted_fixture(fixture: dict[str, Any]) -> dict[str, Any]:
    """Return a strict, recursively allowlisted copy of a primary RW-3 case."""
    validate_fixture(fixture)
    case_id = fixture.get("case_id")
    if case_id not in PRIMARY_CASES or fixture.get("role") != "update_thread":
        raise ValueError("only primary update_thread fixtures may be projected")
    assert_representation_invariant_7(fixture)
    projected = _allowlisted_copy(fixture, _ALLOWLIST)
    if "evaluator_metadata" in projected:
        raise AssertionError("evaluator metadata entered the model projection")
    assert_representation_invariant_7(projected)
    _assert_no_evaluator_data(render_flat(projected))
    _assert_no_evaluator_data(render_structured(projected))
    return projected


def _schema_path(name: str) -> Path:
    return Path(__file__).with_name(name)


def _load_validators() -> Validators:
    fixture_schema = json.loads(
        _schema_path("canonical-fixture.schema.json").read_text(encoding="utf-8")
    )
    assessment_schema = json.loads(
        _schema_path("evidence-assessment.schema.json").read_text(encoding="utf-8")
    )
    output_schema = json.loads(
        _schema_path("model-output.schema.json").read_text(encoding="utf-8")
    )
    for schema in (fixture_schema, assessment_schema, output_schema):
        Draft202012Validator.check_schema(schema)
    return Validators(
        fixture=Draft202012Validator(fixture_schema),
        assessment=Draft202012Validator(assessment_schema),
        output=Draft202012Validator(output_schema),
    )


def _assert_no_evaluator_data(rendered: dict[str, Any]) -> None:
    serialized = canonical_json(rendered)
    forbidden = (
        '"evaluator_metadata"',
        '"expected_decision"',
        '"expected_confidence_change"',
    )
    if any(value in serialized for value in forbidden):
        raise AssertionError("evaluator-only data appears in rendered model input")


def _run_preflight() -> Preflight:
    fixtures = sample_fixtures()
    validators = _load_validators()
    projected: dict[str, dict[str, Any]] = {}
    hashes: dict[str, dict[str, str]] = {}
    for case_id in PRIMARY_CASES:
        fixture = fixtures[case_id]
        validators.fixture.validate(fixture)
        assert_representation_invariant_7(fixture)
        projected_fixture = project_allowlisted_fixture(fixture)
        assert_representation_invariant_7(projected_fixture)
        flat = render_flat(projected_fixture)
        structured = render_structured(projected_fixture)
        _assert_no_evaluator_data(flat)
        _assert_no_evaluator_data(structured)
        projected[case_id] = projected_fixture
        hashes[case_id] = {
            "canonical_fixture_hash": canonical_fixture_hash(fixture),
            "projected_flat_hash": presentation_hash(flat),
            "projected_structured_hash": presentation_hash(structured),
        }
    return Preflight(fixtures, projected, hashes, validators)


def _randomized_schedule(instance_id: str) -> list[dict[str, Any]]:
    rng = random.Random(RANDOMIZATION_SEED)
    schedule: list[dict[str, Any]] = []
    for case_id in PRIMARY_CASES:
        for pair_index in range(1, PAIRS_PER_CASE + 1):
            pair_order = ["F", "S"]
            rng.shuffle(pair_order)
            for order_in_pair, condition in enumerate(pair_order, start=1):
                run_id = (
                    f"{instance_id}-{case_id}-P{pair_index:02d}-{condition}"
                )
                schedule.append(
                    {
                        "run_id": run_id,
                        "pair_index": pair_index,
                        "case_id": case_id,
                        "condition": condition,
                        "order_in_pair": order_in_pair,
                    }
                )
    return schedule


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _manifest(
    preflight: Preflight,
    *,
    instance_id: str,
    base_url: str,
    model: str,
    api_key_env: str,
    temperature: float,
    max_output_tokens: int,
    timeout_seconds: float,
    cost_ceiling_usd: float,
) -> dict[str, Any]:
    schedule = _randomized_schedule(instance_id)
    return {
        "instance_id": instance_id,
        "status": "prepared_not_executed",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "primary_cases": list(PRIMARY_CASES),
        "pairs_per_case": PAIRS_PER_CASE,
        "planned_calls": len(schedule),
        "randomization_seed": RANDOMIZATION_SEED,
        "allowlist_projection_version": ALLOWLIST_PROJECTION_VERSION,
        "prompt_version": PROMPT_VERSION,
        "prompt_hashes": {
            "system_prompt_sha256": _sha256_text(SYSTEM_PROMPT),
            "user_prompt_template_sha256": _sha256_text(USER_PROMPT_TEMPLATE),
        },
        "model_configuration": {
            "base_url": base_url,
            "model": model,
            "api_key_env": api_key_env,
            "temperature": temperature,
            "max_output_tokens": max_output_tokens,
            "timeout_seconds": timeout_seconds,
            "cost_ceiling_usd": cost_ceiling_usd,
            "provider_seed": "not_requested; seed controls run schedule only",
        },
        "retry_policy": {
            "max_transient_retries": MAX_TRANSIENT_RETRIES,
            "retryable_http_statuses": sorted(RETRYABLE_HTTP_STATUSES),
            "retryable_transport_errors": [
                "timeout", "connection_error", "url_error_with_network_reason",
            ],
            "backoff_base_seconds": RETRY_BACKOFF_BASE_SECONDS,
            "backoff_cap_seconds": RETRY_BACKOFF_CAP_SECONDS,
            "invalid_json_retries": 0,
            "schema_failure_retries": 0,
            "symmetric_across_runs": True,
        },
        "data_handling": {
            "boundary": "synthetic canonical fixtures only",
            "evaluator_metadata_sent_to_model": False,
            "api_key_persisted": False,
            "database_access": False,
        },
        "provider_access_preflight": (
            "not_contacted; credential presence is checked at execute time"
        ),
        "fixture_hashes": preflight.hashes,
        "randomized_schedule": schedule,
    }


def _write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _append_ledger(path: Path, record: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(canonical_json(record) + "\n")


def _read_ledger(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(
                    f"invalid ledger JSON on line {line_number}"
                ) from error
            if not isinstance(record, dict):
                raise ValueError(f"ledger line {line_number} is not an object")
            records.append(record)
    return records


def _http_transport(
    url: str,
    headers: Mapping[str, str],
    payload: dict[str, Any],
    timeout: float,
) -> TransportResponse:
    request = Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=dict(headers),
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            return TransportResponse(
                status=response.status,
                body=response.read(),
                headers=dict(response.headers.items()),
            )
    except HTTPError as error:
        return TransportResponse(
            status=error.code,
            body=error.read(),
            headers=dict(error.headers.items()) if error.headers else {},
        )


def _network_error_reason(error: BaseException) -> str | None:
    if isinstance(error, (TimeoutError, socket.timeout)):
        return "timeout"
    if isinstance(error, (ConnectionError, OSError)):
        return "connection_error"
    if isinstance(error, URLError):
        reason = error.reason
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return "timeout"
        if isinstance(reason, (ConnectionError, OSError)):
            return "connection_error"
    return None


def _provider_envelope(
    response: TransportResponse,
) -> tuple[str | None, dict[str, Any]]:
    if not 200 <= response.status < 300:
        return None, {
            "response_model": None,
            "system_fingerprint": None,
            "finish_reason": None,
            "reasoning_content": None,
            "usage": {
                "prompt_tokens": None,
                "completion_tokens": None,
                "total_tokens": None,
            },
        }
    try:
        document = json.loads(response.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, {
            "response_model": None,
            "system_fingerprint": None,
            "finish_reason": None,
            "reasoning_content": None,
            "usage": {
                "prompt_tokens": None,
                "completion_tokens": None,
                "total_tokens": None,
            },
        }
    if not isinstance(document, dict):
        document = {}
    choices = document.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices else {}
    if not isinstance(choice, dict):
        choice = {}
    message = choice.get("message")
    if not isinstance(message, dict):
        message = {}
    raw_content = message.get("content")
    reasoning_content = message.get(
        "reasoning_content", choice.get("reasoning_content")
    )
    usage_doc = document.get("usage")
    if not isinstance(usage_doc, dict):
        usage_doc = {}
    usage = {
        "prompt_tokens": usage_doc.get("prompt_tokens"),
        "completion_tokens": usage_doc.get("completion_tokens"),
        "total_tokens": usage_doc.get("total_tokens"),
    }
    metadata = {
        "response_model": document.get("model"),
        "system_fingerprint": document.get("system_fingerprint"),
        "finish_reason": choice.get("finish_reason"),
        "reasoning_content": (
            reasoning_content if isinstance(reasoning_content, str) else None
        ),
        "usage": usage,
    }
    return (raw_content if isinstance(raw_content, str) else None), metadata


def _schema_errors(
    parsed: Any,
    validators: Validators,
) -> list[str]:
    errors: list[str] = []
    for error in validators.output.iter_errors(parsed):
        location = "$"
        for part in error.absolute_path:
            location += f"[{part!r}]"
        errors.append(f"{location}: {error.message}")
    if isinstance(parsed, dict):
        assessments = parsed.get("evidence_assessment")
        if isinstance(assessments, list):
            for index, assessment in enumerate(assessments):
                for error in validators.assessment.iter_errors(assessment):
                    errors.append(
                        f"$.evidence_assessment[{index}]: {error.message}"
                    )
    return sorted(set(errors))


def _validate_raw_content(
    raw_content: str | None,
    validators: Validators,
) -> tuple[Any | None, bool, list[str]]:
    if raw_content is None:
        return None, False, ["completion message content is missing or not text"]
    try:
        parsed = json.loads(raw_content.strip())
    except json.JSONDecodeError as error:
        return None, False, [str(error)]
    errors = _schema_errors(parsed, validators)
    return parsed, not errors, errors


def _call_provider(
    *,
    item: dict[str, Any],
    rendered: dict[str, Any],
    requested_model: str,
    base_url: str,
    api_key: str,
    temperature: float,
    max_output_tokens: int,
    timeout_seconds: float,
    validators: Validators,
    transport: Transport,
    sleeper: Callable[[float], None],
) -> dict[str, Any]:
    payload = {
        "model": requested_model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": USER_PROMPT_TEMPLATE.format(
                    case_json=canonical_json(rendered)
                ),
            },
        ],
        "max_tokens": max_output_tokens,
        "temperature": temperature,
        "stream": False,
    }
    url = base_url.rstrip("/") + "/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    timestamp = datetime.now(timezone.utc).isoformat()
    started = time.perf_counter()
    retries = 0
    transport_error: str | None = None
    response: TransportResponse | None = None
    while True:
        try:
            response = transport(url, headers, payload, timeout_seconds)
            transport_error = None
            if (
                response.status in RETRYABLE_HTTP_STATUSES
                and retries < MAX_TRANSIENT_RETRIES
            ):
                delay = min(
                    RETRY_BACKOFF_BASE_SECONDS * (2**retries),
                    RETRY_BACKOFF_CAP_SECONDS,
                )
                retries += 1
                sleeper(delay)
                continue
            if not 200 <= response.status < 300:
                transport_error = f"http_status_{response.status}"
            break
        except (
            TimeoutError, socket.timeout, ConnectionError, OSError, URLError
        ) as error:
            reason = _network_error_reason(error)
            if reason is None:
                transport_error = "transport_error"
                break
            if retries >= MAX_TRANSIENT_RETRIES:
                transport_error = reason
                break
            delay = min(
                RETRY_BACKOFF_BASE_SECONDS * (2**retries),
                RETRY_BACKOFF_CAP_SECONDS,
            )
            retries += 1
            sleeper(delay)

    latency = time.perf_counter() - started
    if response is None:
        http_status = None
        raw_content = None
        metadata = {
            "response_model": None,
            "system_fingerprint": None,
            "finish_reason": None,
            "reasoning_content": None,
            "usage": {
                "prompt_tokens": None,
                "completion_tokens": None,
                "total_tokens": None,
            },
        }
    else:
        http_status = response.status
        raw_content, metadata = _provider_envelope(response)
        if (
            200 <= response.status < 300
            and raw_content is None
            and transport_error is None
        ):
            transport_error = "invalid_provider_response_or_missing_completion"
    parsed, contract_valid, schema_errors = _validate_raw_content(
        raw_content, validators
    )
    return {
        "run_id": item["run_id"],
        "pair_index": item["pair_index"],
        "case_id": item["case_id"],
        "condition": item["condition"],
        "order_in_pair": item["order_in_pair"],
        "input_hash": presentation_hash(rendered),
        "requested_model": requested_model,
        "response_model": metadata["response_model"],
        "system_fingerprint": metadata["system_fingerprint"],
        "finish_reason": metadata["finish_reason"],
        "reasoning_content": metadata["reasoning_content"],
        "raw_content": raw_content,
        "http_status": http_status,
        "transport_retries": retries,
        "transport_error": transport_error,
        "latency_seconds": round(latency, 6),
        "usage": metadata["usage"],
        "timestamp_utc": timestamp,
        "parsed_output": parsed,
        "contract_valid": contract_valid,
        "schema_errors": schema_errors,
    }


def _confidence_change_correct(
    parsed: dict[str, Any], expected: dict[str, Any]
) -> bool:
    change = parsed.get("confidence_change")
    if not isinstance(change, dict):
        return False
    transition = expected.get("expected_transition")
    if isinstance(transition, list) and len(transition) == 2:
        return (
            change.get("proposed") is True
            and change.get("from_confidence") == transition[0]
            and change.get("to_confidence") == transition[1]
            and change.get("cause_kind") == "evidence"
            and bool(change.get("evidence_link_id"))
            != bool(change.get("evidence_link_ref"))
        )
    if expected.get("expected_confidence_change") is False:
        return (
            change.get("proposed") is False
            and change.get("from_confidence") is None
            and change.get("to_confidence") is None
            and change.get("cause_kind") is None
            and change.get("evidence_link_id") is None
            and change.get("evidence_link_ref") is None
        )
    return change.get("proposed") is bool(
        expected.get("expected_confidence_change")
    )


def _references_valid(
    parsed: dict[str, Any], fixture: dict[str, Any]
) -> bool:
    hypothesis = fixture.get("hypothesis")
    hypothesis_id = hypothesis.get("id") if isinstance(hypothesis, dict) else None
    links = parsed.get("evidence_links", [])
    if not isinstance(links, list):
        return False
    proposed_refs = {
        link.get("link_ref") for link in links if isinstance(link, dict)
    }
    evidence_link_ids = {
        item.get("evidence_link_id")
        for item in fixture.get("evidence_links", [])
    }
    source_ids = {
        item.get("source_id") for item in fixture.get("unlinked_sources", [])
    }
    source_ids.update(
        item.get("source_id") for item in fixture.get("evidence_links", [])
    )
    observation_ids = {
        item.get("observation_id") for item in fixture.get("observations", [])
    }
    task_ids = {item.get("id") for item in fixture.get("tasks", [])}
    signal_ids = {
        item.get("source_id")
        for item in fixture.get("unlinked_sources", [])
        if item.get("source_kind") == "signal"
    }
    signal_ids.update(
        item.get("source_id")
        for item in fixture.get("evidence_links", [])
        if item.get("source_kind") == "signal"
    )
    outcome_ids: set[Any] = {
        item.get("source_id")
        for item in fixture.get("unlinked_sources", [])
        if item.get("source_kind") == "outcome"
    }
    outcome_ids.update(
        item.get("source_id")
        for item in fixture.get("evidence_links", [])
        if item.get("source_kind") == "outcome"
    )
    for item in fixture.get("outcomes", []):
        outcome_ids.update(
            value for value in (item.get("id"), item.get("source_id"))
            if value is not None
        )
    source_ids.update(outcome_ids)
    valid_by_kind = {
        "evidence_link": evidence_link_ids,
        "proposed_link": proposed_refs,
        "source": source_ids,
        "observation": observation_ids,
        "task": task_ids,
    }
    assessments = parsed.get("evidence_assessment", [])
    if not isinstance(assessments, list):
        return False
    for assessment in assessments:
        if not isinstance(assessment, dict):
            return False
        kind = assessment.get("reference_kind")
        reference = assessment.get("reference")
        if kind not in valid_by_kind or reference not in valid_by_kind[kind]:
            return False
    confidence_change = parsed.get("confidence_change")
    if isinstance(confidence_change, dict):
        existing_link_id = confidence_change.get("evidence_link_id")
        proposed_link_ref = confidence_change.get("evidence_link_ref")
        if (
            existing_link_id is not None
            and existing_link_id not in evidence_link_ids
        ):
            return False
        if proposed_link_ref is not None and proposed_link_ref not in proposed_refs:
            return False
    for link in links:
        if not isinstance(link, dict):
            return False
        source_kind = link.get("source_kind")
        source_id = link.get("source_id")
        if link.get("subject_hypothesis_id") != hypothesis_id:
            return False
        if source_kind == "signal":
            if source_id not in signal_ids:
                return False
        elif source_kind == "outcome":
            if source_id not in outcome_ids:
                return False
        else:
            return False
    return True


def _score_record(
    record: dict[str, Any],
    fixtures: dict[str, dict[str, Any]],
    validators: Validators,
) -> dict[str, Any]:
    case_id = record.get("case_id")
    fixture = fixtures.get(case_id) if isinstance(case_id, str) else None
    if fixture is None:
        checks = {
            "contract_valid": False,
            "case_id_matches": False,
            "decision_correct": False,
            "confidence_change_correct": False,
            "references_valid": False,
        }
        record.update(
            {
                "parsed_output": None,
                "contract_valid": False,
                "schema_errors": ["ledger case_id is not a primary fixture"],
                "automated_checks": checks,
                "evaluator_correct_and_valid": False,
            }
        )
        return checks
    parsed, valid, errors = _validate_raw_content(record.get("raw_content"), validators)
    metadata = fixture.get("evaluator_metadata", {})
    if not isinstance(parsed, dict):
        checks = {
            "contract_valid": valid,
            "case_id_matches": False,
            "decision_correct": False,
            "confidence_change_correct": False,
            "references_valid": False,
        }
    else:
        checks = {
            "contract_valid": valid,
            "case_id_matches": parsed.get("case_id") == case_id,
            "decision_correct": (
                parsed.get("decision") == metadata.get("expected_decision")
            ),
            "confidence_change_correct": _confidence_change_correct(
                parsed, metadata
            ),
            "references_valid": _references_valid(parsed, fixture),
        }
    record.update(
        {
            "parsed_output": parsed,
            "contract_valid": valid,
            "schema_errors": errors,
            "automated_checks": checks,
            "evaluator_correct_and_valid": all(checks.values()),
        }
    )
    return checks


def _pair_model_comparisons(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, int], dict[str, dict[str, Any]]] = defaultdict(dict)
    for record in records:
        grouped[(record["case_id"], record["pair_index"])][
            record["condition"]
        ] = record
    comparisons: list[dict[str, Any]] = []
    for (case_id, pair_index), pair in sorted(grouped.items()):
        flat = pair.get("F")
        structured = pair.get("S")
        flat_model = flat.get("response_model") if flat else None
        structured_model = structured.get("response_model") if structured else None
        match = (
            flat_model == structured_model
            if flat_model is not None and structured_model is not None
            else None
        )
        comparisons.append(
            {
                "case_id": case_id,
                "pair_index": pair_index,
                "pair_model_match": match,
            }
        )
    return comparisons


def _latency_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    values = [
        float(item["latency_seconds"])
        for item in records
        if isinstance(item.get("latency_seconds"), (int, float))
    ]
    if not values:
        return {"count": 0, "min": None, "mean": None, "max": None}
    return {
        "count": len(values),
        "min": round(min(values), 6),
        "mean": round(sum(values) / len(values), 6),
        "max": round(max(values), 6),
    }


def _token_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for name in ("prompt_tokens", "completion_tokens", "total_tokens"):
        values = [
            int(item["usage"][name])
            for item in records
            if isinstance(item.get("usage"), dict)
            and isinstance(item["usage"].get(name), int)
            and not isinstance(item["usage"].get(name), bool)
        ]
        result[name] = {
            "observed": len(values),
            "total": sum(values),
            "mean": round(sum(values) / len(values), 3) if values else None,
        }
    return result


def build_summary(
    records: list[dict[str, Any]],
    fixtures: dict[str, dict[str, Any]],
    validators: Validators,
) -> dict[str, Any]:
    for record in records:
        _score_record(record, fixtures, validators)
    by_case_condition: dict[str, dict[str, Any]] = {}
    for case_id in PRIMARY_CASES:
        by_case_condition[case_id] = {}
        for condition in ("F", "S"):
            selected = [
                item for item in records
                if item.get("case_id") == case_id
                and item.get("condition") == condition
            ]
            denominator = len(selected)
            correct_count = sum(
                bool(item.get("evaluator_correct_and_valid")) for item in selected
            )
            by_case_condition[case_id][condition] = {
                "calls": denominator,
                "contract_valid_count": sum(
                    bool(item.get("contract_valid")) for item in selected
                ),
                "decision_correct_count": sum(
                    bool(item.get("automated_checks", {}).get("decision_correct"))
                    for item in selected
                ),
                "confidence_change_correct_count": sum(
                    bool(
                        item.get("automated_checks", {}).get(
                            "confidence_change_correct"
                        )
                    )
                    for item in selected
                ),
                "references_valid_count": sum(
                    bool(item.get("automated_checks", {}).get("references_valid"))
                    for item in selected
                ),
                "evaluator_correct_and_valid_count": correct_count,
                "denominator": denominator,
                "rate": (
                    round(correct_count / denominator, 6) if denominator else None
                ),
            }
    pair_model_comparisons = _pair_model_comparisons(records)
    model_match_by_pair = {
        (item["case_id"], item["pair_index"]): item["pair_model_match"]
        for item in pair_model_comparisons
    }
    paired: list[dict[str, Any]] = []
    for case_id in PRIMARY_CASES:
        for pair_index in range(1, PAIRS_PER_CASE + 1):
            pair = {
                condition: next(
                    (
                        item for item in records
                        if item.get("case_id") == case_id
                        and item.get("pair_index") == pair_index
                        and item.get("condition") == condition
                    ),
                    None,
                )
                for condition in ("F", "S")
            }
            flat = pair["F"]
            structured = pair["S"]
            flat_correct = (
                bool(flat.get("evaluator_correct_and_valid")) if flat else None
            )
            structured_correct = (
                bool(structured.get("evaluator_correct_and_valid"))
                if structured else None
            )
            difference = (
                int(structured_correct) - int(flat_correct)
                if flat_correct is not None and structured_correct is not None
                else None
            )
            paired.append(
                {
                    "case_id": case_id,
                    "pair_index": pair_index,
                    "F_correct": flat_correct,
                    "S_correct": structured_correct,
                    "S_minus_F": difference,
                    "pair_model_match": model_match_by_pair.get(
                        (case_id, pair_index)
                    ),
                }
            )
    differences = [
        item["S_minus_F"] for item in paired
        if item["S_minus_F"] is not None
    ]
    distinct_models = sorted(
        {
            item["response_model"] for item in records
            if isinstance(item.get("response_model"), str)
            and item["response_model"]
        }
    )
    transport_errors = [item for item in records if item.get("transport_error")]
    transport_reasons = {item.get("transport_error") for item in transport_errors}
    invalid = [item for item in records if not item.get("contract_valid")]
    return {
        "run_count": len(records),
        "by_case_condition": by_case_condition,
        "paired_differences": paired,
        "paired_difference_summary": {
            "denominator": len(differences),
            "mean_S_minus_F": (
                round(sum(differences) / len(differences), 6)
                if differences else None
            ),
        },
        "invalid_output_count": len(invalid),
        "transport_error_count": len(transport_errors),
        "transport_errors_by_reason": dict(
            sorted(
                {
                    reason: sum(
                        item.get("transport_error") == reason
                        for item in transport_errors
                    )
                    for reason in transport_reasons
                }.items()
            )
        ),
        "distinct_response_models": distinct_models,
        "model_drift_detected": len(distinct_models) > 1,
        "pair_model_comparisons": pair_model_comparisons,
        "latency_seconds": _latency_summary(records),
        "tokens": _token_summary(records),
    }


def _write_review_artifacts(
    output_dir: Path,
    records: list[dict[str, Any]],
) -> None:
    ordered = list(records)
    random.Random(RANDOMIZATION_SEED ^ 0xEA4).shuffle(ordered)
    review: list[dict[str, Any]] = []
    unblinding: dict[str, dict[str, Any]] = {}
    for index, record in enumerate(ordered, start=1):
        blind_id = f"BLIND-{index:03d}"
        review.append(
            {
                "blind_id": blind_id,
                "case_id": record.get("case_id"),
                "raw_content": record.get("raw_content"),
                "parsed_output": record.get("parsed_output"),
                "contract_valid": record.get("contract_valid"),
                "schema_errors": record.get("schema_errors", []),
                "automated_checks": record.get("automated_checks", {}),
            }
        )
        unblinding[blind_id] = {
            "run_id": record.get("run_id"),
            "case_id": record.get("case_id"),
            "pair_index": record.get("pair_index"),
            "condition": record.get("condition"),
        }
    _write_json(output_dir / "blinded_review_pack.json", review)
    _write_json(output_dir / "unblinding_key.json", unblinding)


def run_dry_run(
    output_dir: Path,
    *,
    instance_id: str = INSTANCE_ID,
    base_url: str = DEFAULT_BASE_URL,
    model: str = DEFAULT_MODEL,
    api_key_env: str = DEFAULT_API_KEY_ENV,
    temperature: float = DEFAULT_TEMPERATURE,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    cost_ceiling_usd: float = DEFAULT_COST_CEILING_USD,
) -> dict[str, Any]:
    preflight = _run_preflight()
    manifest = _manifest(
        preflight,
        instance_id=instance_id,
        base_url=base_url,
        model=model,
        api_key_env=api_key_env,
        temperature=temperature,
        max_output_tokens=max_output_tokens,
        timeout_seconds=timeout_seconds,
        cost_ceiling_usd=cost_ceiling_usd,
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    _write_json(output_dir / "manifest.json", manifest)
    return manifest


def run_execute(
    output_dir: Path,
    *,
    api_key: str,
    transport: Transport = _http_transport,
    sleeper: Callable[[float], None] = time.sleep,
    instance_id: str = INSTANCE_ID,
    base_url: str = DEFAULT_BASE_URL,
    model: str = DEFAULT_MODEL,
    api_key_env: str = DEFAULT_API_KEY_ENV,
    temperature: float = DEFAULT_TEMPERATURE,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    cost_ceiling_usd: float = DEFAULT_COST_CEILING_USD,
) -> dict[str, Any]:
    if not api_key:
        raise ValueError("API key value is required for execute mode")
    if (
        not math.isfinite(cost_ceiling_usd)
        or cost_ceiling_usd < 0
        or not math.isfinite(temperature)
        or not 0 <= temperature <= 2
        or max_output_tokens < 1
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ValueError("invalid execution configuration")
    preflight = _run_preflight()
    manifest = _manifest(
        preflight,
        instance_id=instance_id,
        base_url=base_url,
        model=model,
        api_key_env=api_key_env,
        temperature=temperature,
        max_output_tokens=max_output_tokens,
        timeout_seconds=timeout_seconds,
        cost_ceiling_usd=cost_ceiling_usd,
    )
    manifest["status"] = "execution_started"
    manifest["executed_calls"] = 0
    output_dir.mkdir(parents=True, exist_ok=True)
    ledger_path = output_dir / "ledger.jsonl"
    if ledger_path.exists():
        raise FileExistsError(
            "ledger.jsonl already exists; refusing to overwrite run data"
        )
    _write_json(output_dir / "manifest.json", manifest)
    records: list[dict[str, Any]] = []
    for item in manifest["randomized_schedule"]:
        fixture = preflight.projected[item["case_id"]]
        rendered = (
            render_flat(fixture) if item["condition"] == "F"
            else render_structured(fixture)
        )
        record = _call_provider(
            item=item,
            rendered=rendered,
            requested_model=model,
            base_url=base_url,
            api_key=api_key,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            timeout_seconds=timeout_seconds,
            validators=preflight.validators,
            transport=transport,
            sleeper=sleeper,
        )
        _score_record(record, preflight.fixtures, preflight.validators)
        records.append(record)
        _append_ledger(ledger_path, record)
        manifest["executed_calls"] = len(records)
        _write_json(output_dir / "manifest.json", manifest)
    summary = build_summary(records, preflight.fixtures, preflight.validators)
    manifest["status"] = "completed"
    _write_json(output_dir / "manifest.json", manifest)
    _write_review_artifacts(output_dir, records)
    _write_json(output_dir / "summary.json", summary)
    return summary


def run_score(input_dir: Path) -> dict[str, Any]:
    ledger_path = input_dir / "ledger.jsonl"
    if not ledger_path.is_file():
        raise FileNotFoundError("ledger.jsonl was not found in input directory")
    preflight = _run_preflight()
    records = _read_ledger(ledger_path)
    summary = build_summary(records, preflight.fixtures, preflight.validators)
    ledger_path.write_text(
        "".join(canonical_json(record) + "\n" for record in records),
        encoding="utf-8",
    )
    _write_review_artifacts(input_dir, records)
    _write_json(input_dir / "summary.json", summary)
    return summary


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Experiment A offline-first runner")
    parser.add_argument(
        "--mode", choices=("dry-run", "execute", "score"), required=True
    )
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--input-dir", type=Path)
    parser.add_argument("--authorize-live-calls", action="store_true")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--instance-id")
    parser.add_argument("--api-key-env", default=DEFAULT_API_KEY_ENV)
    parser.add_argument("--temperature", type=float, default=DEFAULT_TEMPERATURE)
    parser.add_argument(
        "--max-output-tokens", type=int, default=DEFAULT_MAX_OUTPUT_TOKENS
    )
    parser.add_argument(
        "--timeout-seconds", type=float, default=DEFAULT_TIMEOUT_SECONDS
    )
    parser.add_argument(
        "--cost-ceiling-usd", type=float, default=DEFAULT_COST_CEILING_USD
    )
    return parser


def main(
    argv: list[str] | None = None,
    *,
    transport: Transport = _http_transport,
    sleeper: Callable[[float], None] = time.sleep,
) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.mode == "score":
        if args.input_dir is None:
            parser.error("--input-dir is required for score mode")
        try:
            summary = run_score(args.input_dir)
        except (OSError, ValueError) as error:
            parser.error(str(error))
        print(f"Scored {summary['run_count']} ledger records.")
        return 0
    if args.output_dir is None:
        parser.error("--output-dir is required")
    instance_id = args.instance_id or INSTANCE_ID
    if args.mode == "dry-run":
        try:
            run_dry_run(
                args.output_dir,
                instance_id=instance_id,
                base_url=args.base_url,
                model=args.model,
                api_key_env=args.api_key_env,
                temperature=args.temperature,
                max_output_tokens=args.max_output_tokens,
                timeout_seconds=args.timeout_seconds,
                cost_ceiling_usd=args.cost_ceiling_usd,
            )
        except (OSError, ValueError, AssertionError) as error:
            parser.error(str(error))
        print(f"EA-1 preflight complete; manifest written to {args.output_dir}.")
        return 0
    if not args.authorize_live_calls:
        parser.error("execute mode requires --authorize-live-calls")
    if (args.base_url != DEFAULT_BASE_URL or args.model != DEFAULT_MODEL) and (
        args.instance_id is None or not args.instance_id.strip()
        or instance_id == INSTANCE_ID
    ):
        parser.error(
            "non-default base URL/model requires an explicit non-default --instance-id"
        )
    try:
        api_key = os.environ[args.api_key_env]
    except KeyError:
        parser.error(
            f"required API key environment variable is missing: {args.api_key_env}"
        )
    try:
        summary = run_execute(
            args.output_dir,
            api_key=api_key,
            transport=transport,
            sleeper=sleeper,
            instance_id=instance_id,
            base_url=args.base_url,
            model=args.model,
            api_key_env=args.api_key_env,
            temperature=args.temperature,
            max_output_tokens=args.max_output_tokens,
            timeout_seconds=args.timeout_seconds,
            cost_ceiling_usd=args.cost_ceiling_usd,
        )
    except (OSError, ValueError, AssertionError) as error:
        parser.error(str(error))
    print(
        f"Executed {summary['run_count']} calls; "
        f"artifacts written to {args.output_dir}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
