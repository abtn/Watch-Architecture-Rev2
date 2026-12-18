"""Frozen RW-5 apply_decay identity, manifest, and request-event contracts."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Iterable, Literal
from uuid import UUID, uuid5

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

DECAY_TASK_TYPE = "apply_decay"
DECAY_IDENTITY_VERSION = "decay_identity_v1"
DECAY_ALGORITHM_VERSION = "decay_v1"
DECAY_LIMIT_PROFILE_VERSION = "decay_limits_v1"
DECAY_MANIFEST_SCHEMA_VERSION = 1
DECAY_MAX_HYPOTHESES = 500
DECAY_MAX_HISTORY_ROWS = 10_000
DECAY_MAX_TRANSACTION_DURATION_MS = 5_000
DECAY_ALLOWED_WRITES = ("confidence_changes", "hypotheses", "decay_epochs")
DECAY_TASK_NAMESPACE = UUID("6f3d9a8c-4c1b-4c5e-9f2a-1e8b4d7c3a90")
DECAY_REQUEST_EVENT_TYPE = "apply_decay_requested"

_SHA256_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")
_SNAPSHOT_PATTERN = re.compile(r"^snap://sha256/[0-9a-f]{64}$")
_TIMESTAMP_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$")


class DecayIdentityError(ValueError):
    """A frozen decay identity, manifest, or request-event value is invalid."""


def format_decay_timestamp(value: datetime) -> str:
    """Format an aware instant as canonical UTC RFC 3339 with six digits."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise DecayIdentityError("decay_timestamp_must_be_timezone_aware")
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def is_canonical_decay_timestamp(value: object) -> bool:
    if not isinstance(value, str) or not _TIMESTAMP_PATTERN.fullmatch(value):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError:
        return False
    return True


def _require_canonical_timestamp(value: str) -> str:
    if not is_canonical_decay_timestamp(value):
        raise ValueError("invalid_canonical_decay_timestamp")
    return value


def canonical_json(value: object) -> str:
    """Return the one compact, sorted, UTF-8-safe JSON representation."""
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    try:
        return json.dumps(
            value,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
    except (TypeError, ValueError) as error:
        raise DecayIdentityError("decay_value_is_not_canonical_json") from error


def _sha256_bytes(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def _sha256_json(value: object) -> str:
    return _sha256_bytes(canonical_json(value).encode("utf-8"))


class ScheduleSlotDecayTaskRequest(BaseModel):
    """One deterministic apply_decay Task for a Team schedule slot."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    team_id: UUID
    schedule_slot: str = Field(min_length=1, max_length=128)
    algorithm_version: str = DECAY_ALGORITHM_VERSION
    limit_profile_version: str = DECAY_LIMIT_PROFILE_VERSION

    @field_validator("schedule_slot")
    @classmethod
    def _validate_schedule_slot(cls, value: str) -> str:
        if not value or value != value.strip() or len(value) > 128:
            raise ValueError("invalid_schedule_slot")
        return value


class ManualDecayTaskRequest(BaseModel):
    """One deterministic apply_decay Task for an Operator idempotency token."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    team_id: UUID
    idempotency_token: str = Field(min_length=1, max_length=128)
    algorithm_version: str = DECAY_ALGORITHM_VERSION
    limit_profile_version: str = DECAY_LIMIT_PROFILE_VERSION

    @field_validator("idempotency_token")
    @classmethod
    def _validate_idempotency_token(cls, value: str) -> str:
        if not value or value != value.strip() or len(value) > 128:
            raise ValueError("invalid_idempotency_token")
        return value


DecayIdentityKind = Literal["schedule_slot", "manual"]


def decay_request_identity(
    request: ScheduleSlotDecayTaskRequest | ManualDecayTaskRequest,
) -> tuple[DecayIdentityKind, str]:
    if isinstance(request, ScheduleSlotDecayTaskRequest):
        return "schedule_slot", request.schedule_slot
    if isinstance(request, ManualDecayTaskRequest):
        return "manual", request.idempotency_token
    raise DecayIdentityError("typed_decay_task_request_required")


def canonical_decay_task_name(
    request: ScheduleSlotDecayTaskRequest | ManualDecayTaskRequest,
) -> str:
    """Build the canonical, unambiguous UUIDv5 name for a typed request."""
    identity_kind, identity_key = decay_request_identity(request)
    return (
        f"{DECAY_IDENTITY_VERSION}|{DECAY_TASK_TYPE}|"
        f"team:{str(request.team_id).lower()}|{identity_kind}:{identity_key}"
    )


def canonical_decay_task_id(
    request: ScheduleSlotDecayTaskRequest | ManualDecayTaskRequest,
) -> UUID:
    return uuid5(DECAY_TASK_NAMESPACE, canonical_decay_task_name(request))


class DecayManifestEntry(BaseModel):
    """Immutable confidence reconstruction and elapsed-time anchor for a Hypothesis."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    hypothesis_id: UUID
    thread_id: UUID
    baseline_id: UUID | None
    anchor_kind: Literal[
        "evidence_link", "hypothesis_created_event", "epoch_baseline"
    ]
    anchor_id: UUID
    anchor_at: str
    last_eligible_evidence_link_id: UUID | None
    last_confidence_change_id: UUID | None
    last_transition_ordinal: int | None
    reconstructed_confidence: Literal["low", "moderate", "high"]

    @field_validator("anchor_at")
    @classmethod
    def _validate_anchor_at(cls, value: str) -> str:
        return _require_canonical_timestamp(value)

    @field_validator("last_transition_ordinal")
    @classmethod
    def _validate_transition_ordinal(cls, value: int | None) -> int | None:
        if value is not None and (isinstance(value, bool) or value <= 0):
            raise ValueError("invalid_last_transition_ordinal")
        return value


def semantic_manifest_hash(entries: Iterable[DecayManifestEntry]) -> str:
    ordered = sorted(entries, key=lambda entry: str(entry.hypothesis_id))
    return _sha256_json([entry.model_dump(mode="json") for entry in ordered])


class DecayManifestEnvelope(BaseModel):
    """Frozen semantic decay input plus separated operational clock metadata."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal[1] = 1
    task_id: UUID
    team_id: UUID
    identity_kind: DecayIdentityKind
    identity_key: str = Field(min_length=1, max_length=128)
    as_of: str
    team_revision_watermark: int = Field(ge=0)
    epoch_id: UUID
    epoch_ordinal: int = Field(ge=1)
    policy_version: int = Field(ge=1)
    algorithm_version: str = Field(min_length=1, max_length=32)
    decay_window_seconds: int | float = Field(gt=0)
    decay_action: str = Field(min_length=1)
    limit_profile_version: str = Field(min_length=1, max_length=32)
    max_hypotheses: int = DECAY_MAX_HYPOTHESES
    max_history_rows: int = DECAY_MAX_HISTORY_ROWS
    max_transaction_duration_ms: int = DECAY_MAX_TRANSACTION_DURATION_MS
    entries: list[DecayManifestEntry]
    semantic_manifest_hash: str
    observed_last_clock_at: str
    clock_rebase_generation: int = Field(ge=0)

    @field_validator("as_of", "observed_last_clock_at")
    @classmethod
    def _validate_timestamps(cls, value: str) -> str:
        return _require_canonical_timestamp(value)

    @field_validator("identity_key")
    @classmethod
    def _validate_identity_key(cls, value: str) -> str:
        if value != value.strip() or not value:
            raise ValueError("invalid_decay_identity_key")
        return value

    @field_validator(
        "team_revision_watermark",
        "epoch_ordinal",
        "policy_version",
        "clock_rebase_generation",
    )
    @classmethod
    def _validate_integer_fields(cls, value: int) -> int:
        if isinstance(value, bool):
            raise ValueError("invalid_decay_integer_field")
        return value

    @field_validator(
        "max_hypotheses",
        "max_history_rows",
        "max_transaction_duration_ms",
    )
    @classmethod
    def _validate_limit_profile(
        cls, value: int, info: ValidationInfo
    ) -> int:
        field_name = info.field_name
        if field_name is None:
            raise ValueError("decay_limit_profile_field_name_missing")
        expected = {
            "max_hypotheses": DECAY_MAX_HYPOTHESES,
            "max_history_rows": DECAY_MAX_HISTORY_ROWS,
            "max_transaction_duration_ms": DECAY_MAX_TRANSACTION_DURATION_MS,
        }[field_name]
        if isinstance(value, bool) or value != expected:
            raise ValueError("decay_limit_profile_value_mismatch")
        return value

    @field_validator("semantic_manifest_hash")
    @classmethod
    def _validate_manifest_hash_shape(cls, value: str) -> str:
        if not _SHA256_PATTERN.fullmatch(value):
            raise ValueError("invalid_semantic_manifest_hash")
        return value

    @model_validator(mode="after")
    def _validate_manifest(self) -> "DecayManifestEnvelope":
        entry_ids = [str(entry.hypothesis_id) for entry in self.entries]
        if entry_ids != sorted(entry_ids):
            raise ValueError("decay_manifest_entries_not_sorted")
        if len(entry_ids) != len(set(entry_ids)):
            raise ValueError("decay_manifest_duplicate_hypothesis")
        if self.semantic_manifest_hash != semantic_manifest_hash(self.entries):
            raise ValueError("decay_semantic_manifest_hash_mismatch")
        if self.limit_profile_version != DECAY_LIMIT_PROFILE_VERSION:
            raise ValueError("decay_limit_profile_version_unsupported")
        if self.task_id != _canonical_task_id_for_identity(
            self.team_id,
            self.identity_kind,
            self.identity_key,
            self.algorithm_version,
            self.limit_profile_version,
        ):
            raise ValueError("decay_manifest_task_identity_mismatch")
        return self


def _canonical_task_id_for_identity(
    team_id: UUID,
    identity_kind: DecayIdentityKind,
    identity_key: str,
    algorithm_version: str,
    limit_profile_version: str,
) -> UUID:
    if identity_kind == "schedule_slot":
        return canonical_decay_task_id(
            ScheduleSlotDecayTaskRequest(
                team_id=team_id,
                schedule_slot=identity_key,
                algorithm_version=algorithm_version,
                limit_profile_version=limit_profile_version,
            )
        )
    return canonical_decay_task_id(
        ManualDecayTaskRequest(
            team_id=team_id,
            idempotency_token=identity_key,
            algorithm_version=algorithm_version,
            limit_profile_version=limit_profile_version,
        )
    )


_SEMANTIC_EXCLUDED_FIELDS = frozenset(
    {"observed_last_clock_at", "clock_rebase_generation"}
)


def build_decay_semantic_request_fingerprint(
    envelope: DecayManifestEnvelope,
) -> str:
    semantic = envelope.model_dump(
        mode="json",
        exclude={
            "observed_last_clock_at": True,
            "clock_rebase_generation": True,
        },
    )
    return _sha256_json(semantic)


def build_decay_envelope_integrity_hash(envelope: DecayManifestEnvelope) -> str:
    """Hash all canonical envelope bytes, including operational clock metadata."""
    return _sha256_bytes(canonical_json(envelope).encode("utf-8"))


def serialize_decay_manifest(envelope: DecayManifestEnvelope) -> bytes:
    return canonical_json(envelope).encode("utf-8")


def parse_decay_manifest_bytes(content: bytes) -> DecayManifestEnvelope:
    try:
        raw = json.loads(content.decode("utf-8"))
        envelope = DecayManifestEnvelope.model_validate(raw)
    except (UnicodeDecodeError, json.JSONDecodeError, ValidationError) as error:
        raise DecayIdentityError("decay_manifest_snapshot_invalid") from error
    if serialize_decay_manifest(envelope) != content:
        raise DecayIdentityError("decay_manifest_snapshot_not_canonical")
    return envelope


class DecayRequestEventPayload(BaseModel):
    """Strict schema for the immutable apply_decay_requested Event payload."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal[1] = 1
    task_id: UUID
    team_id: UUID
    manifest_snapshot_ref: str
    manifest_content_hash: str
    semantic_manifest_hash: str
    semantic_request_fingerprint: str
    envelope_integrity_hash: str
    observed_last_clock_at: str
    clock_rebase_generation: int = Field(ge=0)
    as_of: str
    team_revision_watermark: int = Field(ge=0)
    epoch_id: UUID
    epoch_ordinal: int = Field(ge=1)
    policy_version: int = Field(ge=1)
    algorithm_version: str = Field(min_length=1, max_length=32)
    limit_profile_version: str = Field(min_length=1, max_length=32)
    identity_kind: DecayIdentityKind
    identity_key: str = Field(min_length=1, max_length=128)
    requested_by_principal: str = Field(min_length=1, max_length=255)

    @field_validator(
        "manifest_content_hash",
        "semantic_manifest_hash",
        "semantic_request_fingerprint",
        "envelope_integrity_hash",
    )
    @classmethod
    def _validate_hashes(cls, value: str) -> str:
        if not _SHA256_PATTERN.fullmatch(value):
            raise ValueError("invalid_decay_request_hash")
        return value

    @field_validator("manifest_snapshot_ref")
    @classmethod
    def _validate_snapshot_ref(cls, value: str) -> str:
        if not _SNAPSHOT_PATTERN.fullmatch(value):
            raise ValueError("invalid_decay_manifest_snapshot_ref")
        return value

    @field_validator("observed_last_clock_at", "as_of")
    @classmethod
    def _validate_event_timestamps(cls, value: str) -> str:
        return _require_canonical_timestamp(value)

    @field_validator(
        "clock_rebase_generation",
        "team_revision_watermark",
        "epoch_ordinal",
        "policy_version",
    )
    @classmethod
    def _validate_event_integers(cls, value: int) -> int:
        if isinstance(value, bool):
            raise ValueError("invalid_decay_request_integer")
        return value

    @field_validator("identity_key")
    @classmethod
    def _validate_event_identity_key(cls, value: str) -> str:
        if not value or value != value.strip():
            raise ValueError("invalid_decay_request_identity_key")
        return value

    @field_validator("requested_by_principal")
    @classmethod
    def _validate_requester(cls, value: str) -> str:
        if not value or value != value.strip():
            raise ValueError("invalid_decay_request_principal")
        return value

    @model_validator(mode="after")
    def _validate_payload_identity(self) -> "DecayRequestEventPayload":
        expected_ref = (
            "snap://sha256/" + self.manifest_content_hash.removeprefix("sha256:")
        )
        if self.manifest_snapshot_ref != expected_ref:
            raise ValueError("decay_request_snapshot_hash_mismatch")
        if self.task_id != _canonical_task_id_for_identity(
            self.team_id,
            self.identity_kind,
            self.identity_key,
            self.algorithm_version,
            self.limit_profile_version,
        ):
            raise ValueError("decay_request_event_task_identity_mismatch")
        return self


def build_request_event_payload(
    *,
    envelope: DecayManifestEnvelope,
    manifest_snapshot_ref: str,
    manifest_content_hash: str,
    requested_by_principal: str,
) -> dict[str, object]:
    """Build the exact immutable apply_decay_requested v1 Event payload."""
    payload = DecayRequestEventPayload(
        task_id=envelope.task_id,
        team_id=envelope.team_id,
        manifest_snapshot_ref=manifest_snapshot_ref,
        manifest_content_hash=manifest_content_hash,
        semantic_manifest_hash=envelope.semantic_manifest_hash,
        semantic_request_fingerprint=build_decay_semantic_request_fingerprint(envelope),
        envelope_integrity_hash=build_decay_envelope_integrity_hash(envelope),
        observed_last_clock_at=envelope.observed_last_clock_at,
        clock_rebase_generation=envelope.clock_rebase_generation,
        as_of=envelope.as_of,
        team_revision_watermark=envelope.team_revision_watermark,
        epoch_id=envelope.epoch_id,
        epoch_ordinal=envelope.epoch_ordinal,
        policy_version=envelope.policy_version,
        algorithm_version=envelope.algorithm_version,
        limit_profile_version=envelope.limit_profile_version,
        identity_kind=envelope.identity_kind,
        identity_key=envelope.identity_key,
        requested_by_principal=requested_by_principal,
    )
    if not _SNAPSHOT_PATTERN.fullmatch(manifest_snapshot_ref):
        raise DecayIdentityError("invalid_decay_manifest_snapshot_ref")
    if not _SHA256_PATTERN.fullmatch(manifest_content_hash):
        raise DecayIdentityError("invalid_decay_manifest_content_hash")
    if (
        manifest_snapshot_ref
        != "snap://sha256/" + manifest_content_hash.removeprefix("sha256:")
    ):
        raise DecayIdentityError("decay_manifest_snapshot_hash_mismatch")
    expected_content_hash = _sha256_bytes(serialize_decay_manifest(envelope))
    if manifest_content_hash != expected_content_hash:
        raise DecayIdentityError("decay_manifest_content_hash_mismatch")
    return payload.model_dump(mode="json")


def parse_request_event_payload(
    payload: object,
) -> DecayRequestEventPayload:
    """Validate a stored request Event without accepting extensions or coercions."""
    try:
        return DecayRequestEventPayload.model_validate(payload)
    except ValidationError as error:
        raise DecayIdentityError("decay_request_event_payload_invalid") from error
