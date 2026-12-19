"""Offline tests for the Experiment A EA-0–EA-2 runner."""
from __future__ import annotations

import copy
import json
from typing import Any, Mapping

import pytest

from research.experiment_a import runner
from research.experiment_a.canonical_fixtures import (
    assert_representation_invariant_7,
    canonical_fixture_hash,
    canonical_json,
    presentation_hash,
    RW3_ARRAYS,
    render_flat,
    render_structured,
    sample_fixtures,
)


class FakeTransport:
    def __init__(
        self, responses: list[runner.TransportResponse] | None = None
    ) -> None:
        self.responses = list(responses or [])
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self,
        url: str,
        headers: Mapping[str, str],
        payload: dict[str, Any],
        timeout: float,
    ) -> runner.TransportResponse:
        self.calls.append(
            {
                "url": url, "headers": dict(headers),
                "payload": payload, "timeout": timeout,
            }
        )
        if self.responses:
            return self.responses.pop(0)
        user_content = payload["messages"][1]["content"]
        case_json = user_content.split("Case information (JSON):\n", 1)[1]
        rendered = json.loads(case_json)
        return completion_response(rendered["case_id"])


def completion_output(case_id: str) -> dict[str, Any]:
    if case_id == "RW3-03":
        return {
            "case_id": case_id,
            "decision": "increase",
            "confidence_change": {
                "proposed": True,
                "from_confidence": "low",
                "to_confidence": "high",
                "cause_kind": "evidence",
                "evidence_link_id": None,
                "evidence_link_ref": "link-003",
            },
            "evidence_links": [
                {
                    "operation": "create",
                    "link_ref": "link-003",
                    "source_kind": "signal",
                    "source_id": "sig-003",
                    "stance": "supports",
                    "subject_hypothesis_id": "hyp-003",
                }
            ],
            "evidence_assessment": [],
            "justification": "The completed measurement supports the hypothesis.",
        }
    return {
        "case_id": case_id,
        "decision": "hold",
        "confidence_change": {
            "proposed": False,
            "from_confidence": None,
            "to_confidence": None,
            "cause_kind": None,
            "evidence_link_id": None,
            "evidence_link_ref": None,
        },
        "evidence_links": [],
        "evidence_assessment": [],
        "justification": "The requested measurement remains pending.",
    }


def completion_response(
    case_id: str,
    *,
    model: str = runner.DEFAULT_MODEL,
    output: dict[str, Any] | None = None,
) -> runner.TransportResponse:
    document = {
        "id": "response-001",
        "model": model,
        "system_fingerprint": "fp-offline",
        "choices": [
            {
                "finish_reason": "stop",
                "message": {
                    "content": json.dumps(output or completion_output(case_id)),
                    "reasoning_content": "Offline deterministic test response.",
                },
            }
        ],
        "usage": {
            "prompt_tokens": 100,
            "completion_tokens": 50,
            "total_tokens": 150,
        },
    }
    return runner.TransportResponse(
        200, json.dumps(document).encode("utf-8"), {"x-test": "offline"}
    )


@pytest.fixture
def fixtures() -> dict[str, dict[str, Any]]:
    return copy.deepcopy(sample_fixtures())


@pytest.fixture
def validators() -> runner.Validators:
    return runner._load_validators()


def call_one(
    *,
    case_id: str = "RW3-03",
    condition: str = "F",
    transport: FakeTransport | None = None,
    validators: runner.Validators | None = None,
) -> dict[str, Any]:
    values = sample_fixtures()
    fixture = runner.project_allowlisted_fixture(values[case_id])
    rendered = (
        render_flat(fixture) if condition == "F" else render_structured(fixture)
    )
    client = transport or FakeTransport()
    return runner._call_provider(
        item={
            "run_id": f"test-{case_id}-{condition}",
            "pair_index": 1,
            "case_id": case_id,
            "condition": condition,
            "order_in_pair": 1,
        },
        rendered=rendered,
        requested_model=runner.DEFAULT_MODEL,
        base_url=runner.DEFAULT_BASE_URL,
        api_key="offline-test-key",
        temperature=runner.DEFAULT_TEMPERATURE,
        max_output_tokens=runner.DEFAULT_MAX_OUTPUT_TOKENS,
        timeout_seconds=runner.DEFAULT_TIMEOUT_SECONDS,
        validators=validators or runner._load_validators(),
        transport=client,
        sleeper=lambda _delay: None,
    )


def test_project_allowlist_strips_nested_extensions_and_evaluator_metadata(fixtures):
    source = fixtures["RW3-03"]
    source["hypothesis"]["scope"]["unregistered_dimension"] = "must not pass"
    source["unlinked_sources"][0]["measurement_uncertainty"] = {
        "interval": [0.1, 0.2]
    }
    source["unlinked_sources"][0]["alternative_explanations"][0][
        "private_evaluator_note"
    ] = "must not pass"
    source["evaluator_metadata"]["expected_confidence_change"] = True

    projected = runner.project_allowlisted_fixture(source)
    assert projected["hypothesis"]["scope"] == {
        "population": "population-P",
        "conditions": ["C1", "C2", "C3"],
    }
    assert "measurement_uncertainty" not in projected["unlinked_sources"][0]
    assert "private_evaluator_note" not in projected["unlinked_sources"][0][
        "alternative_explanations"
    ][0]
    assert "evaluator_metadata" not in projected
    assert projected["unlinked_sources"][0]["measurement"] == source[
        "unlinked_sources"
    ][0]["measurement"]
    expected_hypothesis = copy.deepcopy(source["hypothesis"])
    expected_hypothesis["scope"].pop("unregistered_dimension")
    assert projected["hypothesis"] == expected_hypothesis
    assert_representation_invariant_7(source)
    assert_representation_invariant_7(projected)
    for rendered in (render_flat(projected), render_structured(projected)):
        serialized = canonical_json(rendered)
        assert '"evaluator_metadata"' not in serialized
        assert '"expected_decision"' not in serialized
        assert '"expected_confidence_change"' not in serialized


def test_allowlist_preserves_all_current_primary_fixture_fields(fixtures):
    for case_id in runner.PRIMARY_CASES:
        source = fixtures[case_id]
        projected = runner.project_allowlisted_fixture(source)
        assert projected["case_id"] == source["case_id"]
        assert projected["role"] == source["role"] == "update_thread"
        assert projected["hypothesis"] == source["hypothesis"]
        for name in RW3_ARRAYS:
            assert projected[name] == source[name]
        assert "evaluator_metadata" not in projected
        assert_representation_invariant_7(projected)


def test_dry_run_manifest_schedule_hashes_and_zero_transport_calls(tmp_path):
    transport = FakeTransport()
    first = tmp_path / "first"
    second = tmp_path / "second"
    manifest = runner.run_dry_run(first)
    other = runner.run_dry_run(second)
    assert transport.calls == []
    assert manifest["planned_calls"] == 20
    assert len(manifest["randomized_schedule"]) == 20
    assert [
        (entry["case_id"], entry["pair_index"], entry["condition"])
        for entry in manifest["randomized_schedule"]
    ] == [
        (entry["case_id"], entry["pair_index"], entry["condition"])
        for entry in other["randomized_schedule"]
    ]
    assert manifest["randomized_schedule"] == other["randomized_schedule"]
    assert {case: sum(x["case_id"] == case for x in manifest["randomized_schedule"])
            for case in runner.PRIMARY_CASES} == {"RW3-03": 10, "RW3-13": 10}
    values = sample_fixtures()
    for case_id in runner.PRIMARY_CASES:
        fixture = runner.project_allowlisted_fixture(values[case_id])
        assert manifest["fixture_hashes"][case_id]["canonical_fixture_hash"] == (
            canonical_fixture_hash(values[case_id])
        )
        assert manifest["fixture_hashes"][case_id]["projected_flat_hash"] == (
            presentation_hash(render_flat(fixture))
        )
        assert manifest["fixture_hashes"][case_id]["projected_structured_hash"] == (
            presentation_hash(render_structured(fixture))
        )
    written = json.loads((first / "manifest.json").read_text(encoding="utf-8"))
    assert written["randomized_schedule"] == manifest["randomized_schedule"]
    assert not (first / "ledger.jsonl").exists()


def test_execute_requires_explicit_authorization(tmp_path, monkeypatch):
    monkeypatch.setenv(runner.DEFAULT_API_KEY_ENV, "offline-key")
    with pytest.raises(SystemExit):
        runner.main(
            ["--mode", "execute", "--output-dir", str(tmp_path)],
            transport=FakeTransport(),
        )


def test_execute_requires_api_key_environment_variable(tmp_path, monkeypatch):
    monkeypatch.delenv(runner.DEFAULT_API_KEY_ENV, raising=False)
    with pytest.raises(SystemExit):
        runner.main(
            [
                "--mode", "execute", "--output-dir", str(tmp_path),
                "--authorize-live-calls",
            ],
            transport=FakeTransport(),
        )


@pytest.mark.parametrize(
    "override",
    [
        ["--base-url", "https://example.invalid/v1"],
        ["--model", "different-model"],
    ],
)
def test_execute_requires_distinct_instance_for_nondefault_config(
    tmp_path, monkeypatch, override
):
    monkeypatch.setenv(runner.DEFAULT_API_KEY_ENV, "offline-key")
    with pytest.raises(SystemExit):
        runner.main(
            [
                "--mode", "execute", "--output-dir", str(tmp_path),
                "--authorize-live-calls", *override,
            ],
            transport=FakeTransport(),
        )


def test_execute_accepts_nondefault_config_with_distinct_instance(
    tmp_path, monkeypatch
):
    monkeypatch.setenv(runner.DEFAULT_API_KEY_ENV, "offline-key")
    transport = FakeTransport()
    result = runner.main(
        [
            "--mode", "execute", "--output-dir", str(tmp_path),
            "--authorize-live-calls", "--model", "alternate-model",
            "--instance-id", "EA-alternate-v1",
        ],
        transport=transport,
    )
    assert result == 0
    assert len(transport.calls) == 20
    assert json.loads((tmp_path / "manifest.json").read_text())["instance_id"] == (
        "EA-alternate-v1"
    )


def test_full_fake_execution_writes_blind_artifacts_and_per_case_summary(tmp_path):
    transport = FakeTransport()
    summary = runner.run_execute(
        tmp_path, api_key="offline-key", transport=transport,
        sleeper=lambda _delay: None,
    )
    assert len(transport.calls) == 20
    assert all(call["url"] == runner.DEFAULT_BASE_URL + "/chat/completions"
               for call in transport.calls)
    assert all(
        call["headers"]["Authorization"] == "Bearer offline-key"
        for call in transport.calls
    )
    assert all(
        call["payload"]["messages"][0]["content"] == runner.SYSTEM_PROMPT
        for call in transport.calls
    )
    assert all(
        "flat" not in call["payload"]["messages"][0]["content"].lower()
        and "structured" not in call["payload"]["messages"][0]["content"].lower()
        for call in transport.calls
    )
    assert (tmp_path / "manifest.json").is_file()
    assert (tmp_path / "ledger.jsonl").is_file()
    assert (tmp_path / "blinded_review_pack.json").is_file()
    assert (tmp_path / "unblinding_key.json").is_file()
    assert (tmp_path / "summary.json").is_file()
    ledger = [
        json.loads(line)
        for line in (tmp_path / "ledger.jsonl").read_text().splitlines()
    ]
    assert len(ledger) == 20
    assert all(
        key in ledger[0]
        for key in (
            "run_id", "pair_index", "case_id", "condition", "order_in_pair",
            "input_hash", "requested_model", "response_model", "system_fingerprint",
            "finish_reason", "reasoning_content", "raw_content", "http_status",
            "transport_retries", "transport_error", "latency_seconds", "usage",
            "timestamp_utc",
        )
    )
    review = json.loads((tmp_path / "blinded_review_pack.json").read_text())
    unblinding = json.loads((tmp_path / "unblinding_key.json").read_text())
    assert len(review) == len(unblinding) == 20
    for item in review:
        assert set(item) == {
            "blind_id", "case_id", "raw_content", "parsed_output", "contract_valid",
            "schema_errors", "automated_checks",
        }
        assert not {"condition", "order_in_pair", "input_hash", "run_id"} & set(item)
        assert item["blind_id"] in unblinding
    assert all(
        not isinstance(value, str) or value not in {"F", "S"}
        for item in review
        for value in item.values()
    )
    assert summary["run_count"] == 20
    assert summary["invalid_output_count"] == 0
    assert summary["transport_error_count"] == 0
    assert summary["by_case_condition"]["RW3-03"]["F"]["calls"] == 5
    assert summary["by_case_condition"]["RW3-03"]["S"]["rate"] == 1.0
    assert summary["by_case_condition"]["RW3-13"]["F"]["rate"] == 1.0
    assert summary["by_case_condition"]["RW3-13"]["S"]["denominator"] == 5
    assert all(item["S_minus_F"] == 0 for item in summary["paired_differences"])
    assert all(
        item["pair_model_match"] is True for item in summary["paired_differences"]
    )
    manifest_text = (tmp_path / "manifest.json").read_text(encoding="utf-8")
    assert "offline-key" not in manifest_text


def test_transient_http_statuses_retry_twice_then_succeed(validators):
    output = completion_response("RW3-03")
    transport = FakeTransport(
        [
            runner.TransportResponse(429, b"{}", {}),
            runner.TransportResponse(503, b"{}", {}),
            output,
        ]
    )
    record = call_one(transport=transport, validators=validators)
    assert len(transport.calls) == 3
    assert record["transport_retries"] == 2
    assert record["http_status"] == 200
    assert record["contract_valid"] is True


@pytest.mark.parametrize(
    "body",
    [
        b'{"choices":[{"message":{"content":"not-json"}}]}',
        json.dumps(
            {
                "model": runner.DEFAULT_MODEL,
                "choices": [{
                    "finish_reason": "stop",
                    "message": {"content": json.dumps({
                        **completion_output("RW3-03"),
                        "unexpected": "closed-schema violation",
                    })},
                }],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1,
                          "total_tokens": 2},
            }
        ).encode(),
    ],
)
def test_invalid_json_and_schema_failure_are_not_retried_verbatim(body, validators):
    provider_document = json.loads(body)
    transport = FakeTransport(
        [runner.TransportResponse(200, json.dumps(provider_document).encode(), {})]
    )
    record = call_one(transport=transport, validators=validators)
    assert len(transport.calls) == 1
    assert record["transport_retries"] == 0
    assert record["contract_valid"] is False
    assert record["raw_content"] is not None
    assert record["schema_errors"]
    assert record["raw_content"] == provider_document["choices"][0]["message"][
        "content"
    ]


def test_model_drift_is_reported_across_calls(tmp_path):
    class DriftingTransport:
        def __init__(self) -> None:
            self.count = 0

        def __call__(
            self,
            url: str,
            headers: Mapping[str, str],
            payload: dict[str, Any],
            timeout: float,
        ) -> runner.TransportResponse:
            self.count += 1
            user_content = payload["messages"][1]["content"]
            case_json = user_content.split("Case information (JSON):\n", 1)[1]
            case_id = json.loads(case_json)["case_id"]
            model = "model-a" if self.count % 2 else "model-b"
            return completion_response(case_id, model=model)

    summary = runner.run_execute(
        tmp_path, api_key="offline-key", transport=DriftingTransport(),
        sleeper=lambda _delay: None,
    )
    assert summary["distinct_response_models"] == ["model-a", "model-b"]
    assert summary["model_drift_detected"] is True
    assert all(
        item["pair_model_match"] is False
        for item in summary["pair_model_comparisons"]
    )
    assert all(
        item["pair_model_match"] is False for item in summary["paired_differences"]
    )


def test_score_mode_reproduces_summary_from_ledger_deterministically(tmp_path):
    runner.run_execute(
        tmp_path, api_key="offline-key", transport=FakeTransport(),
        sleeper=lambda _delay: None,
    )
    first = runner.run_score(tmp_path)
    first_bytes = (tmp_path / "summary.json").read_bytes()
    second = runner.run_score(tmp_path)
    second_bytes = (tmp_path / "summary.json").read_bytes()
    assert canonical_json(first) == canonical_json(second)
    assert first_bytes == second_bytes
    assert len(json.loads((tmp_path / "blinded_review_pack.json").read_text())) == 20


def test_retry_policy_is_shared_by_both_conditions(validators):
    for condition in ("F", "S"):
        transport = FakeTransport(
            [
                runner.TransportResponse(503, b"{}", {}),
                completion_response("RW3-03"),
            ]
        )
        record = call_one(
            condition=condition, transport=transport, validators=validators
        )
        assert record["transport_retries"] == 1
        assert record["contract_valid"] is True


def test_timeout_and_connection_errors_receive_symmetric_retries(validators):
    class IntermittentTransport:
        def __init__(self) -> None:
            self.calls = 0

        def __call__(
            self,
            url: str,
            headers: Mapping[str, str],
            payload: dict[str, Any],
            timeout: float,
        ) -> runner.TransportResponse:
            self.calls += 1
            if self.calls == 1:
                raise TimeoutError("offline timeout")
            if self.calls == 2:
                raise ConnectionError("offline connection reset")
            return completion_response("RW3-03")

    transport = IntermittentTransport()
    record = call_one(transport=transport, validators=validators)
    assert transport.calls == 3
    assert record["transport_retries"] == 2
    assert record["http_status"] == 200
    assert record["contract_valid"] is True


def test_retryable_status_stops_after_two_retries(validators):
    transport = FakeTransport(
        [
            runner.TransportResponse(429, b"{}", {}),
            runner.TransportResponse(503, b"{}", {}),
            runner.TransportResponse(503, b"{}", {}),
        ]
    )
    record = call_one(transport=transport, validators=validators)
    assert len(transport.calls) == 3
    assert record["transport_retries"] == runner.MAX_TRANSIENT_RETRIES
    assert record["http_status"] == 503
    assert record["transport_error"] == "http_status_503"
    assert record["contract_valid"] is False
