"""Frozen deterministic v1 matcher primitives and semantic fingerprints."""

from __future__ import annotations

import hashlib
import json
import math
import struct
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Mapping, Sequence, cast
from uuid import UUID

from core.knowledge_index import CHUNKING_VERSION

TRIAGE_MATCHER_ID = "rw4.chunk_max_cosine"
TRIAGE_MATCHER_VERSION = "v1"
TRIAGE_CHUNKING_VERSION = CHUNKING_VERSION

# Historical D4b pilot: 18 live text-embedding-bge-m3 pairs; .650000 gave 9/9 TP.
# R8 Phase 0 Operator Option 1 selects .575000 as an interim operating point.
MINIMUM_SCORE_THRESHOLD = Decimal("0.575000")
WINNER_MARGIN = Decimal("0.050000")
SCORE_DECIMAL_PLACES = 6
SCORE_QUANTUM = Decimal("0.000001")

MAX_CANDIDATE_THREADS = 64
MAX_EVIDENCE_SIGNALS_PER_THREAD = 32
MAX_EVIDENCE_SIGNALS_TOTAL = 128
MAX_CHUNKS_PER_SIGNAL = 64
MAX_RECEIPT_PAYLOAD_BYTES = 65536

MATCHER_PARAMETERS: dict[str, object] = {
    "minimum_threshold": "0.575000",
    "winner_margin": "0.050000",
    "score_decimal_places": SCORE_DECIMAL_PLACES,
    "rounding": "ROUND_HALF_UP",
    "max_candidate_threads": MAX_CANDIDATE_THREADS,
    "max_evidence_signals_per_thread": MAX_EVIDENCE_SIGNALS_PER_THREAD,
    "max_evidence_signals_total": MAX_EVIDENCE_SIGNALS_TOTAL,
    "max_chunks_per_signal": MAX_CHUNKS_PER_SIGNAL,
    "max_receipt_payload_bytes": MAX_RECEIPT_PAYLOAD_BYTES,
}

# Immutable v1 receipts created before the interim R8 recalibration retain the
# matcher parameters that were in force when they were assessed. These exact
# historical maps are accepted only for receipt validation/replay; new
# assessments always use MATCHER_PARAMETERS above.
HISTORICAL_MATCHER_PARAMETERS: tuple[dict[str, object], ...] = (
    {**MATCHER_PARAMETERS, "minimum_threshold": "0.650000"},
    {**MATCHER_PARAMETERS, "minimum_threshold": "0.820000"},
)


def is_supported_matcher_parameters(value: object) -> bool:
    """Recognize current parameters and the two historical v1 receipt maps."""
    return isinstance(value, dict) and (
        value == MATCHER_PARAMETERS
        or any(value == historical for historical in HISTORICAL_MATCHER_PARAMETERS)
    )


class TriageMatcherInputError(ValueError):
    """A malformed vector or fingerprint input cannot be scored safely."""


def canonical_json_bytes(value: object) -> bytes:
    """Serialize a JSON value using the frozen compact UTF-8 v1 encoding."""
    try:
        return json.dumps(
            value,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise TriageMatcherInputError(
            "triage_non_canonical_fingerprint_input"
        ) from error


def _sha256_json(value: object) -> str:
    return "sha256:" + hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _float32_vector(vector: Sequence[object]) -> tuple[float, ...]:
    if isinstance(vector, (str, bytes, bytearray)) or not isinstance(vector, Sequence):
        raise TriageMatcherInputError("triage_chunk_vector_not_a_sequence")
    dimensions = len(vector)
    if dimensions <= 0 or dimensions > 0xFFFFFFFF:
        raise TriageMatcherInputError("triage_chunk_dimensions_invalid")

    values: list[float] = []
    for value in vector:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TriageMatcherInputError("triage_chunk_non_numeric_vector_value")
        number = float(value)
        if not math.isfinite(number):
            raise TriageMatcherInputError("triage_chunk_non_finite_vector_value")
        try:
            packed = struct.pack("<f", number)
        except (OverflowError, struct.error) as error:
            raise TriageMatcherInputError(
                "triage_chunk_non_finite_float32_vector_value"
            ) from error
        normalized = struct.unpack("<f", packed)[0]
        if not math.isfinite(normalized):
            raise TriageMatcherInputError(
                "triage_chunk_non_finite_float32_vector_value"
            )
        values.append(normalized)

    if not any(value != 0.0 for value in values):
        raise TriageMatcherInputError("triage_chunk_zero_norm_vector")
    return tuple(values)


def vector_fingerprint(vector: Sequence[object]) -> str:
    """Hash uint32 dimensions and little-endian IEEE-754 float32 coordinates."""
    normalized = _float32_vector(vector)
    packed = struct.pack("<I", len(normalized)) + struct.pack(
        f"<{len(normalized)}f", *normalized
    )
    return "sha256:" + hashlib.sha256(packed).hexdigest()


def cosine_similarity_decimal(
    v1: Sequence[object], v2: Sequence[object]
) -> Decimal:
    """Return cosine similarity over float32-normalized vectors at six decimals."""
    left = _float32_vector(v1)
    right = _float32_vector(v2)
    if len(left) != len(right):
        raise TriageMatcherInputError("triage_chunk_dimension_mismatch")

    dot = math.fsum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(math.fsum(value * value for value in left))
    right_norm = math.sqrt(math.fsum(value * value for value in right))
    if left_norm == 0.0 or right_norm == 0.0:
        raise TriageMatcherInputError("triage_chunk_zero_norm_vector")

    similarity = dot / (left_norm * right_norm)
    similarity = max(-1.0, min(1.0, similarity))
    return Decimal(str(similarity)).quantize(
        SCORE_QUANTUM, rounding=ROUND_HALF_UP
    )


def _text_id(value: object, field: str) -> str:
    if isinstance(value, UUID):
        return str(value)
    if not isinstance(value, str) or not value:
        raise TriageMatcherInputError(f"triage_fingerprint_{field}_invalid")
    return value


def _mapping(value: object, field: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TriageMatcherInputError(f"triage_fingerprint_{field}_invalid")
    return value


def signal_projection_fingerprint(
    signals: Sequence[Mapping[str, Any]],
) -> str:
    """Fingerprint every consulted parent Signal, including zero-chunk parents.

    KnowledgeChunk.id is intentionally omitted: projection rebuilds may replace
    surrogate row IDs without changing semantic chunk identity.
    """
    records: list[dict[str, object]] = []
    for signal_value in signals:
        signal = _mapping(signal_value, "signal")
        signal_id = _text_id(signal.get("signal_id"), "signal_id")
        snapshot_ref = signal.get("snapshot_ref")
        content_hash = signal.get("content_hash")
        if not isinstance(snapshot_ref, str) or not isinstance(content_hash, str):
            raise TriageMatcherInputError("triage_fingerprint_signal_snapshot_invalid")
        chunks_value = signal.get("chunks")
        if not isinstance(chunks_value, Sequence) or isinstance(
            chunks_value, (str, bytes, bytearray)
        ):
            raise TriageMatcherInputError("triage_fingerprint_signal_chunks_invalid")
        chunks: list[dict[str, object]] = []
        for chunk_value in chunks_value:
            chunk = _mapping(chunk_value, "chunk")
            chunk_index = chunk.get("chunk_index")
            embedding_dimensions = chunk.get("embedding_dimensions")
            if (
                type(chunk_index) is not int
                or chunk_index < 0
                or type(embedding_dimensions) is not int
                or embedding_dimensions <= 0
            ):
                raise TriageMatcherInputError(
                    "triage_fingerprint_chunk_metadata_invalid"
                )
            chunks.append(
                {
                    "chunk_index": chunk_index,
                    "chunk_hash": _text_id(chunk.get("chunk_hash"), "chunk_hash"),
                    "chunking_version": _text_id(
                        chunk.get("chunking_version"), "chunking_version"
                    ),
                    "embedding_space_key": _text_id(
                        chunk.get("embedding_space_key"), "embedding_space_key"
                    ),
                    "embedding_dimensions": embedding_dimensions,
                    "vector_fingerprint": _text_id(
                        chunk.get("vector_fingerprint"), "vector_fingerprint"
                    ),
                }
            )
        chunks.sort(key=lambda item: cast(int, item["chunk_index"]))
        if len({item["chunk_index"] for item in chunks}) != len(chunks):
            raise TriageMatcherInputError("triage_fingerprint_duplicate_chunk_index")
        records.append(
            {
                "signal_id": signal_id,
                "snapshot_ref": snapshot_ref,
                "content_hash": content_hash,
                "chunks": chunks,
            }
        )
    records.sort(key=lambda item: str(item["signal_id"]))
    if len({item["signal_id"] for item in records}) != len(records):
        raise TriageMatcherInputError("triage_fingerprint_duplicate_signal_id")
    return _sha256_json({"schema_version": 1, "signals": records})


def candidate_profile_fingerprint(
    threads: Sequence[Mapping[str, Any]],
) -> str:
    """Fingerprint matcher-relevant Thread, Hypothesis and EvidenceLink state."""
    records: list[dict[str, object]] = []
    for thread_value in threads:
        thread = _mapping(thread_value, "thread")
        hypotheses_value = thread.get("hypotheses", ())
        links_value = thread.get("evidence_links", ())
        if not isinstance(hypotheses_value, Sequence) or isinstance(
            hypotheses_value, (str, bytes, bytearray)
        ):
            raise TriageMatcherInputError("triage_fingerprint_hypotheses_invalid")
        if not isinstance(links_value, Sequence) or isinstance(
            links_value, (str, bytes, bytearray)
        ):
            raise TriageMatcherInputError("triage_fingerprint_evidence_links_invalid")

        hypotheses: list[dict[str, object]] = []
        for value in hypotheses_value:
            hypothesis = _mapping(value, "hypothesis")
            hypotheses.append(
                {
                    "hypothesis_id": _text_id(
                        hypothesis.get("hypothesis_id"), "hypothesis_id"
                    ),
                    "status": _text_id(hypothesis.get("status"), "hypothesis_status"),
                }
            )
        hypotheses.sort(key=lambda item: str(item["hypothesis_id"]))

        evidence_links: list[dict[str, object]] = []
        for value in links_value:
            link = _mapping(value, "evidence_link")
            signal_id = link.get("signal_id")
            if signal_id is None:
                raise TriageMatcherInputError(
                    "triage_fingerprint_evidence_signal_id_invalid"
                )
            evidence_links.append(
                {
                    "evidence_link_id": _text_id(
                        link.get("evidence_link_id"), "evidence_link_id"
                    ),
                    "hypothesis_id": _text_id(
                        link.get("hypothesis_id"), "hypothesis_id"
                    ),
                    "signal_id": _text_id(signal_id, "signal_id"),
                    "stance": _text_id(link.get("stance"), "stance"),
                    "snapshot_ref": link.get("snapshot_ref"),
                    "snapshot_hash": link.get("snapshot_hash"),
                }
            )
        evidence_links.sort(key=lambda item: str(item["evidence_link_id"]))

        records.append(
            {
                "thread_id": _text_id(thread.get("thread_id"), "thread_id"),
                "team_id": _text_id(thread.get("team_id"), "team_id"),
                "domain": _text_id(thread.get("domain"), "domain"),
                "status": _text_id(thread.get("status"), "thread_status"),
                "hypotheses": hypotheses,
                "evidence_links": evidence_links,
            }
        )
    records.sort(key=lambda item: str(item["thread_id"]))
    if len({item["thread_id"] for item in records}) != len(records):
        raise TriageMatcherInputError("triage_fingerprint_duplicate_thread_id")
    return _sha256_json({"schema_version": 1, "threads": records})


def assessment_fingerprint(
    *,
    request_fingerprint: str,
    embedding_space_key: str,
    assessment_team_revision: int,
    candidate_profile_fingerprint_value: str,
    signal_projection_fingerprint_value: str,
    consulted_signal_ids: Sequence[str | UUID],
    candidate_scores: Sequence[Mapping[str, Any]],
    selected_result: Mapping[str, Any],
    candidate_profile_complete: bool = True,
    signal_projection_complete: bool = True,
    candidate_scan: Mapping[str, Any] | None = None,
    matcher_parameters: Mapping[str, Any] | None = None,
) -> str:
    """Hash the complete immutable matcher inputs, bounded assessment and result."""
    if type(assessment_team_revision) is not int or assessment_team_revision < 0:
        raise TriageMatcherInputError("triage_assessment_team_revision_invalid")
    signal_ids = sorted(str(value) for value in consulted_signal_ids)
    if len(set(signal_ids)) != len(signal_ids):
        raise TriageMatcherInputError("triage_assessment_duplicate_consulted_signal")
    scores = [dict(value) for value in candidate_scores]
    scores.sort(key=lambda item: str(item.get("thread_id", "")))
    return _sha256_json(
        {
            "schema_version": 1,
            "request_fingerprint": request_fingerprint,
            "matcher": {
                "matcher_id": TRIAGE_MATCHER_ID,
                "matcher_version": TRIAGE_MATCHER_VERSION,
                "chunking_version": TRIAGE_CHUNKING_VERSION,
                "embedding_space_key": embedding_space_key,
                "parameters": dict(
                    MATCHER_PARAMETERS
                    if matcher_parameters is None
                    else matcher_parameters
                ),
            },
            "assessment_team_revision": assessment_team_revision,
            "candidate_profile_fingerprint": candidate_profile_fingerprint_value,
            "signal_projection_fingerprint": signal_projection_fingerprint_value,
            "consulted_signal_ids": signal_ids,
            "candidate_scores": scores,
            "candidate_profile_complete": candidate_profile_complete,
            "signal_projection_complete": signal_projection_complete,
            "candidate_scan": dict(candidate_scan or {}),
            "selected_result": dict(selected_result),
        }
    )
