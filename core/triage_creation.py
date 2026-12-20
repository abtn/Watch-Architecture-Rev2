"""Frozen RW4-2 triage Task request, matching-pin, and fingerprint contracts."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from core.triage_identity import (
    TRIAGE_IDENTITY_VERSION,
    TRIAGE_TASK_TYPE,
)

_SHA256_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")
_AS_OF_PATTERN = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$"
)
_REQUEST_EVENT_TYPE = "triage_signal_requested"
_REQUEST_FINGERPRINT_DOMAIN = "watch.rw4.triage-signal-request.v1"
_REQUEST_PAYLOAD_KEYS = frozenset(
    {
        "schema_version",
        "task_id",
        "team_id",
        "signal_id",
        "signal_snapshot_ref",
        "signal_content_hash",
        "as_of",
        "team_revision_watermark",
        "policy_version",
        "matcher_id",
        "matcher_version",
        "embedding_space_key",
        "chunking_version",
        "requested_by_principal",
        "request_fingerprint",
        "matching_pins",
        "matching_pins_hash",
    }
)


class TriageSignalTaskError(RuntimeError):
    """Base error for a rejected triage Task creation or replay."""


class TriageSignalTaskValidationError(TriageSignalTaskError):
    """The invocation or persisted request has an invalid shape."""


class TriageSignalTaskConfigurationError(TriageSignalTaskError):
    """Required code-owned triage configuration has not been accepted."""


class TriageSignalTaskIneligible(TriageSignalTaskError):
    """The Team, Signal, or current policy is not eligible for triage."""


class TriageSignalTaskConflict(TriageSignalTaskError):
    """The canonical Task identity is already bound to different semantics."""


class TriageSignalTaskCorrupt(TriageSignalTaskError):
    """The canonical Task or immutable request Event is inconsistent."""


class TriageSignalTaskProtocolError(TriageSignalTaskError):
    """A non-retryable concurrency or database protocol invariant failed."""


class TriageSignalTaskRetryExhausted(TriageSignalTaskError):
    """The outer transaction owner exhausted its three invocation budget."""


class TriageSignalMatchingPins(BaseModel):
    """Strict immutable v1 matching pins with frozen D4b production values."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal[1] = 1
    matcher_id: str = Field(min_length=1, strict=True)
    matcher_version: str = Field(min_length=1, strict=True)
    embedding_space_key: str = Field(min_length=1, strict=True)
    chunking_version: str = Field(min_length=1, strict=True)

    @field_validator("schema_version", mode="before")
    @classmethod
    def _require_integer_one(cls, value: object) -> object:
        if type(value) is not int or value != 1:
            raise ValueError("schema_version_must_be_integer_one")
        return value

    @field_validator(
        "matcher_id",
        "matcher_version",
        "embedding_space_key",
        "chunking_version",
    )
    @classmethod
    def _require_non_blank_string(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("matching_pin_must_be_non_empty")
        return value


class TriageSignalTaskRequest(BaseModel):
    """Minimal host request; Team and authority are derived from the principal."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    signal_id: UUID


@dataclass(frozen=True)
class TriageSignalTaskResult:
    """Creation, replay, or opaque post-lock retry result from Control Room."""

    outcome: Literal["created", "replayed", "retry_required"]
    task_id: UUID | None
    team_id: UUID
    policy_version: int | None = None
    as_of: str | None = None
    team_revision_watermark: int | None = None
    requested_by_principal: str | None = None


# Captured via OpenAICompatibleEmbeddingProvider against the live LM Studio API.
# Endpoint: http://192.168.1.51:1234/v1; model: text-embedding-bge-m3;
# dimensions: 1024; revision:
# metadata-sha256:e8ffcf172118d67251eccbf45916e407b7e0537deef08f70bbd62e86518e9c69.
# configuration='{"adapter":"openai-embeddings-v1",
# "base_url":"http://192.168.1.51:1234/v1",
# "request_contract":"openai-compatible-embeddings-v1"}'
# base_url is hashed into configuration; host/provider changes require an
# intentional pin update.
_CURRENT_TRIAGE_MATCHING_PINS: TriageSignalMatchingPins | None = (
    TriageSignalMatchingPins(
        schema_version=1,
        matcher_id="rw4.chunk_max_cosine",
        matcher_version="v1",
        embedding_space_key=(
            "sha256:085c228afad8207e4c1693c161901d33266ad6835de78e13001a2db8aa19ed1b"
        ),
        chunking_version="r6d-char-1200-overlap-150-v1",
    )
)


def current_triage_matching_pins() -> TriageSignalMatchingPins:
    """Return frozen production pins; fail closed if configuration is unavailable."""
    if _CURRENT_TRIAGE_MATCHING_PINS is None:
        raise TriageSignalTaskConfigurationError(
            "triage_matching_pins_not_configured"
        )
    return _CURRENT_TRIAGE_MATCHING_PINS


def require_matching_pins(
    matching_pins: TriageSignalMatchingPins | None,
) -> TriageSignalMatchingPins:
    """Resolve code-owned pins, retaining an explicit test/internal declaration seam."""
    if matching_pins is None:
        return current_triage_matching_pins()
    if not isinstance(matching_pins, TriageSignalMatchingPins):
        raise TriageSignalTaskValidationError(
            "typed_triage_matching_pins_required"
        )
    return matching_pins


def canonical_json(value: object) -> str:
    """Serialize validated JSON with the frozen compact UTF-8 representation."""
    try:
        return json.dumps(
            value,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
    except (TypeError, ValueError) as error:
        raise TriageSignalTaskValidationError(
            "triage_request_contains_non_canonical_json"
        ) from error


def _sha256(value: object) -> str:
    return "sha256:" + hashlib.sha256(
        canonical_json(value).encode("utf-8")
    ).hexdigest()


def matching_pins_payload(
    matching_pins: TriageSignalMatchingPins,
) -> dict[str, object]:
    return matching_pins.model_dump(mode="json")


def matching_pins_hash(matching_pins: TriageSignalMatchingPins) -> str:
    return _sha256(matching_pins_payload(matching_pins))


def build_request_fingerprint(
    *,
    task_id: UUID,
    team_id: UUID,
    signal_id: UUID,
    signal_snapshot_ref: str,
    signal_content_hash: str,
    policy_version: int,
    matching_pins: TriageSignalMatchingPins,
) -> str:
    """Hash the exact semantic v1 preimage; first-writer metadata is excluded."""
    pins = matching_pins_payload(matching_pins)
    pins_hash = matching_pins_hash(matching_pins)
    preimage = {
        "domain": _REQUEST_FINGERPRINT_DOMAIN,
        "schema_version": 1,
        "operation": TRIAGE_TASK_TYPE,
        "task_type": TRIAGE_TASK_TYPE,
        "identity_version": TRIAGE_IDENTITY_VERSION,
        "task_id": str(task_id),
        "team_id": str(team_id),
        "signal_id": str(signal_id),
        "signal_snapshot_ref": signal_snapshot_ref,
        "signal_content_hash": signal_content_hash,
        "policy_version": policy_version,
        "matching_pins": pins,
        "matching_pins_hash": pins_hash,
    }
    return _sha256(preimage)


def format_as_of(value: datetime) -> str:
    """Format PostgreSQL clock_timestamp as UTC RFC 3339 with six digits."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise TriageSignalTaskValidationError(
            "triage_as_of_must_be_timezone_aware"
        )
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def build_request_event_payload(
    *,
    task_id: UUID,
    team_id: UUID,
    signal_id: UUID,
    signal_snapshot_ref: str,
    signal_content_hash: str,
    as_of: datetime,
    team_revision_watermark: int,
    policy_version: int,
    requested_by_principal: str,
    matching_pins: TriageSignalMatchingPins,
) -> dict[str, object]:
    """Build the exact 17-key immutable triage_signal_requested Event v1 payload."""
    if not _SHA256_PATTERN.fullmatch(signal_content_hash):
        raise TriageSignalTaskValidationError("invalid_signal_content_hash")
    if not isinstance(signal_snapshot_ref, str) or not signal_snapshot_ref:
        raise TriageSignalTaskValidationError("invalid_signal_snapshot_ref")
    if (
        isinstance(team_revision_watermark, bool)
        or not isinstance(team_revision_watermark, int)
        or team_revision_watermark < 0
    ):
        raise TriageSignalTaskValidationError(
            "invalid_team_revision_watermark"
        )
    if (
        isinstance(policy_version, bool)
        or not isinstance(policy_version, int)
        or policy_version <= 0
    ):
        raise TriageSignalTaskValidationError("invalid_policy_version")
    if (
        not isinstance(requested_by_principal, str)
        or not requested_by_principal
        or len(requested_by_principal) > 255
    ):
        raise TriageSignalTaskValidationError(
            "invalid_requested_by_principal"
        )

    pins = matching_pins_payload(matching_pins)
    pins_hash = matching_pins_hash(matching_pins)
    fingerprint = build_request_fingerprint(
        task_id=task_id,
        team_id=team_id,
        signal_id=signal_id,
        signal_snapshot_ref=signal_snapshot_ref,
        signal_content_hash=signal_content_hash,
        policy_version=policy_version,
        matching_pins=matching_pins,
    )
    payload: dict[str, object] = {
        "schema_version": 1,
        "task_id": str(task_id),
        "team_id": str(team_id),
        "signal_id": str(signal_id),
        "signal_snapshot_ref": signal_snapshot_ref,
        "signal_content_hash": signal_content_hash,
        "as_of": format_as_of(as_of),
        "team_revision_watermark": team_revision_watermark,
        "policy_version": policy_version,
        "matcher_id": matching_pins.matcher_id,
        "matcher_version": matching_pins.matcher_version,
        "embedding_space_key": matching_pins.embedding_space_key,
        "chunking_version": matching_pins.chunking_version,
        "requested_by_principal": requested_by_principal,
        "request_fingerprint": fingerprint,
        "matching_pins": pins,
        "matching_pins_hash": pins_hash,
    }
    if frozenset(payload) != _REQUEST_PAYLOAD_KEYS:
        raise TriageSignalTaskProtocolError("triage_request_payload_key_drift")
    return payload


def is_canonical_uuid(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def is_sha256(value: object) -> bool:
    return isinstance(value, str) and bool(_SHA256_PATTERN.fullmatch(value))


def is_canonical_as_of(value: object) -> bool:
    if not isinstance(value, str) or not _AS_OF_PATTERN.fullmatch(value):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError:
        return False
    return True


def request_event_payload_keys() -> frozenset[str]:
    """Return the immutable v1 key set for defensive replay validation."""
    return _REQUEST_PAYLOAD_KEYS


def request_event_type() -> str:
    return _REQUEST_EVENT_TYPE
