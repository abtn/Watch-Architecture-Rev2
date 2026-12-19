"""RW4-3 Transaction 2 triage finalization and immutable replay checks."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping, NoReturn
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

import core.database_locking as database_locking
import core.models as models
import core.state_assessment as state_assessment
import core.triage_identity as triage_identity
import core.triage_matcher as triage_matcher
import core.triage_receipt as triage_receipt


def _not_finalizable(reason: str) -> NoReturn:
    from core.task_runtime import TaskNotFinalizable

    raise TaskNotFinalizable(reason)


def _stale() -> NoReturn:
    from core.task_runtime import TriageAssessmentStaleError

    raise TriageAssessmentStaleError()


def _validate_task_identity(
    task: models.Task, attempt: int, *, done: bool = False
) -> None:
    expected_status = "done" if done else "running"
    budget = task.budget
    valid_budget = (
        isinstance(budget, dict)
        and set(budget) == {"max_tool_calls", "max_cost_usd", "deadline_seconds"}
        and type(budget.get("max_tool_calls")) is int
        and budget.get("max_tool_calls") == 0
        and type(budget.get("max_cost_usd")) is float
        and budget.get("max_cost_usd") == 0.0
        and type(budget.get("deadline_seconds")) is int
        and budget.get("deadline_seconds") == 60
    )
    if (
        task.task_type != "triage_signal"
        or task.status != expected_status
        or type(task.attempt_count) is not int
        or task.attempt_count != attempt
        or task.signal_id is None
        or task.identity_version != triage_identity.TRIAGE_IDENTITY_VERSION
        or task.allowed_writes != []
        or task.max_attempts != 3
        or type(task.max_attempts) is not int
        or task.objective_id is not None
        or task.plan_id is not None
        or task.plan_action_id is not None
        or (task.completed_at is not None and not done)
        or not valid_budget
        or (
            triage_identity.canonical_triage_task_id(task.team_id, task.signal_id)
            != task.id
        )
    ):
        _not_finalizable("triage_task_identity_or_attempt_invalid")
    if type(task.policy_version) is not int or task.policy_version <= 0:
        _not_finalizable("triage_task_policy_version_invalid")


def _selected_matches_observation(
    selected: Mapping[str, Any], signal_triage: Any
) -> bool:
    return (
        getattr(signal_triage, "signal_id", None) is not None
        and selected.get("disposition") == getattr(signal_triage, "disposition", None)
        and selected.get("thread_id")
        == (
            str(signal_triage.thread_id)
            if getattr(signal_triage, "thread_id", None) is not None
            else None
        )
        and selected.get("duplicate_of_signal_id")
        == (
            str(signal_triage.duplicate_of_signal_id)
            if getattr(signal_triage, "duplicate_of_signal_id", None) is not None
            else None
        )
        and selected.get("reason_code") == getattr(signal_triage, "reason_code", None)
        and selected.get("signal_id", str(signal_triage.signal_id))
        == str(signal_triage.signal_id)
    )


def _canonical_association(
    session: Session, team: models.Team, signal: models.Signal
) -> models.TeamCanonicalSignal:
    canonical = session.scalar(
        select(models.TeamCanonicalSignal).where(
            models.TeamCanonicalSignal.team_id == team.id,
            models.TeamCanonicalSignal.content_hash == signal.content_hash,
        )
    )
    if canonical is None:
        _not_finalizable("triage_team_canonical_signal_association_missing")
    return canonical


def _current_membership(
    session: Session, *, team: models.Team, task_as_of: Any, incoming_signal_id: UUID
) -> tuple[
    list[models.Thread],
    list[models.Hypothesis],
    list[models.EvidenceLink],
    list[UUID],
]:
    threads = triage_receipt._candidate_threads(session, team, task_as_of)
    hypotheses = triage_receipt._discover_candidate_rows(
        session, team=team, threads=threads, as_of=task_as_of
    )
    links = triage_receipt._discover_evidence_links(
        session, team=team, hypotheses=hypotheses, as_of=task_as_of
    )
    eligible = [
        link
        for link in links
        if link.snapshot_ref is not None
        and link.snapshot_hash is not None
        and link.signal_id is not None
        and link.hypothesis_id is not None
    ]
    signal_ids = sorted(
        {
            incoming_signal_id,
            *(link.signal_id for link in eligible if link.signal_id is not None),
        }
    )
    return threads, hypotheses, links, signal_ids


def _recorded_membership(payload: Mapping[str, Any]) -> tuple[list[UUID], list[UUID]]:
    try:
        thread_ids = sorted(
            UUID(item["thread_id"]) for item in payload["candidate_profiles"]
        )
        hypothesis_ids = sorted(
            UUID(hypothesis["hypothesis_id"])
            for profile in payload["candidate_profiles"]
            for hypothesis in profile["hypotheses"]
        )
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        _not_finalizable("triage_receipt_candidate_membership_corrupt")
        raise AssertionError from error
    if len(set(thread_ids)) != len(thread_ids) or len(set(hypothesis_ids)) != len(
        hypothesis_ids
    ):
        _not_finalizable("triage_receipt_candidate_membership_corrupt")
    return thread_ids, hypothesis_ids


def _recorded_thread_status(
    payload: Mapping[str, Any],
    thread_id: UUID,
    *,
    error_code: str = "triage_receipt_candidate_profile_invalid",
) -> str:
    profiles = payload.get("candidate_profiles")
    if not isinstance(profiles, list) or any(
        not isinstance(profile, dict) for profile in profiles
    ):
        _not_finalizable(error_code)
    matches = [
        profile for profile in profiles if profile.get("thread_id") == str(thread_id)
    ]
    if len(matches) != 1:
        _not_finalizable(error_code)
    status = matches[0].get("status")
    if not isinstance(status, str) or status not in {"active", "dormant"}:
        _not_finalizable(error_code)
    return status


def _incomplete_overflow_still_holds(
    session: Session,
    *,
    payload: Mapping[str, Any],
    team: models.Team,
    task_as_of: Any,
    signal_id: UUID,
) -> bool:
    scan = payload.get("candidate_scan")
    if not isinstance(scan, dict):
        return False
    selected = payload.get("selected_result")
    if (
        isinstance(selected, dict)
        and selected.get("disposition") == "deferred"
        and selected.get("reason_code") == "no_eligible_thread"
    ):
        return not triage_receipt._candidate_threads(session, team, task_as_of)
    candidate_lower_bound = scan.get("candidate_count_lower_bound")
    if (
        type(candidate_lower_bound) is int
        and candidate_lower_bound > triage_matcher.MAX_CANDIDATE_THREADS
    ):
        current = triage_receipt._candidate_threads(session, team, task_as_of)
        return len(current) > triage_matcher.MAX_CANDIDATE_THREADS
    reason = scan.get("reason")
    if reason == "candidate_profile_payload_bound_exceeded":
        try:
            threads = triage_receipt._candidate_threads(
                session, team, task_as_of
            )
            triage_receipt._discover_candidate_rows(
                session, team=team, threads=threads, as_of=task_as_of
            )
        except triage_receipt.TriageReceiptError:
            return True
        return False
    if reason == "evidence_payload_bound_exceeded":
        try:
            threads = triage_receipt._candidate_threads(
                session, team, task_as_of
            )
            hypotheses = triage_receipt._discover_candidate_rows(
                session, team=team, threads=threads, as_of=task_as_of
            )
            triage_receipt._discover_evidence_links(
                session, team=team, hypotheses=hypotheses, as_of=task_as_of
            )
        except triage_receipt.TriageReceiptError:
            return True
        return False
    if reason == "chunk_count_bound_exceeded":
        ids = [UUID(value) for value in payload["consulted_signal_ids"]]
        counts = session.execute(
            select(
                models.KnowledgeChunk.signal_id,
                func.count(models.KnowledgeChunk.id),
            )
            .where(
                models.KnowledgeChunk.signal_id.in_(ids),
                models.KnowledgeChunk.embedding_space_key
                == payload["embedding_space_key"],
                models.KnowledgeChunk.chunking_version == payload["chunking_version"],
            )
            .group_by(models.KnowledgeChunk.signal_id)
        ).all()
        return any(count > triage_matcher.MAX_CHUNKS_PER_SIGNAL for _, count in counts)
    evidence_lower_bound = scan.get("evidence_signal_count_lower_bound")
    if type(evidence_lower_bound) is int:
        threads = triage_receipt._candidate_threads(session, team, task_as_of)
        hypotheses = triage_receipt._discover_candidate_rows(
            session, team=team, threads=threads, as_of=task_as_of
        )
        exceeded, _ = triage_receipt._evidence_signal_bound_exceeded(
            session, team=team, hypotheses=hypotheses, as_of=task_as_of
        )
        return exceeded
    # A compacted receipt has no retained evidence from which its size cause
    # can be reconstructed safely. Fail closed rather than bless an unknown
    # incomplete assessment.
    return False


def finalize_triage_in_session(
    session: Session,
    *,
    coordinator: database_locking.CanonicalLockCoordinator,
    task: models.Task,
    observation: Any,
) -> models.SignalDisposition:
    """Validate a committed receipt and stage its disposition in Transaction 2."""
    from core.task_runtime import TaskNotFinalizable

    triage_receipt._validate_task(task, task.id, observation.attempt)
    request, signal = triage_receipt._validate_request_event(session, task)
    receipt_result = triage_receipt._existing_receipt(
        session, task=task, signal=signal, request=request
    )
    if receipt_result is None or receipt_result.payload is None:
        raise TaskNotFinalizable("triage_assessment_receipt_missing")
    receipt = receipt_result.payload

    team = coordinator.lock_team(task.team_id)
    try:
        triage_receipt._validate_team_policy(
            session, team, signal, task, request
        )
    except triage_receipt.TriageReceiptError as error:
        if error.reason in {
            "triage_team_not_active",
            "triage_team_policy_missing",
            "triage_team_policy_version_superseded",
            "triage_signal_source_not_in_greatest_team_policy",
            "triage_signal_team_domain_mismatch",
        }:
            _stale()
        raise
    assessment_team_revision = receipt.get("assessment_team_revision")
    if (
        type(assessment_team_revision) is not int
        or assessment_team_revision < request.team_revision_watermark
        or team.world_memory_revision < assessment_team_revision
    ):
        _stale()
    triage_receipt._require_intake_witness(
        session, team_id=team.id, signal=signal, as_of=request.task_as_of
    )
    canonical = _canonical_association(session, team, signal)
    selected = receipt["selected_result"]
    if (
        observation.signal_triage.signal_id != signal.id
        or not _selected_matches_observation(selected, observation.signal_triage)
    ):
        raise TaskNotFinalizable("triage_observation_receipt_mismatch")

    recorded_match: tuple[UUID, str] | None = None
    if selected["disposition"] == "matched":
        winner_id = UUID(selected["thread_id"])
        recorded_match = (
            winner_id,
            _recorded_thread_status(receipt, winner_id),
        )

    if selected["disposition"] == "duplicate":
        canonical_id = UUID(selected["duplicate_of_signal_id"])
        if canonical.canonical_signal_id != canonical_id or canonical_id == signal.id:
            _stale()
        locked = triage_receipt._lock_signals(session, [signal.id, canonical_id])
        incoming = locked[signal.id]
        winner = locked[canonical_id]
        for row in (incoming, winner):
            if row.domain != team.domain or row.content_hash != signal.content_hash:
                _stale()
            triage_receipt._require_intake_witness(
                session, team_id=team.id, signal=row, as_of=request.task_as_of
            )
        if (
            incoming.snapshot_ref != signal.snapshot_ref
            or incoming.content_hash != signal.content_hash
        ):
            _stale()
    else:
        if canonical.canonical_signal_id != signal.id:
            _stale()
        scan = receipt.get("candidate_scan")
        if not isinstance(scan, dict):
            raise TaskNotFinalizable("triage_receipt_candidate_scan_invalid")
        if scan.get("complete") is False:
            locked = triage_receipt._lock_signals(session, [signal.id])
            incoming = locked[signal.id]
            if (
                incoming.snapshot_ref != signal.snapshot_ref
                or incoming.content_hash != signal.content_hash
                or incoming.domain != team.domain
            ):
                _stale()
            triage_receipt._require_intake_witness(
                session, team_id=team.id, signal=incoming, as_of=request.task_as_of
            )
            if not _incomplete_overflow_still_holds(
                session,
                payload=receipt,
                team=team,
                task_as_of=request.task_as_of,
                signal_id=signal.id,
            ):
                _stale()
        elif scan.get("complete") is True:
            try:
                threads, hypotheses, links, consulted_ids = _current_membership(
                    session,
                    team=team,
                    task_as_of=request.task_as_of,
                    incoming_signal_id=signal.id,
                )
            except triage_receipt.TriageReceiptError:
                _stale()
            recorded_threads, recorded_hypotheses = _recorded_membership(receipt)
            recorded_signals = [
                UUID(value) for value in receipt["consulted_signal_ids"]
            ]
            if (
                [row.id for row in threads] != recorded_threads
                or [row.id for row in hypotheses] != recorded_hypotheses
                or consulted_ids != recorded_signals
            ):
                _stale()

            locked_threads = list(
                coordinator.lock_threads(recorded_threads)
            )
            locked_hypotheses = list(
                coordinator.lock_hypotheses(recorded_hypotheses)
            )
            # Re-read links after the child locks; a membership change here is
            # still rejected before any parent models.Signal lock or projection read.
            try:
                links = triage_receipt._discover_evidence_links(
                    session,
                    team=team,
                    hypotheses=locked_hypotheses,
                    as_of=request.task_as_of,
                )
            except triage_receipt.TriageReceiptError:
                _stale()
            eligible_links = [
                link
                for link in links
                if link.snapshot_ref is not None
                and link.snapshot_hash is not None
                and link.signal_id is not None
                and link.hypothesis_id is not None
            ]
            current_signal_ids = sorted(
                {
                    signal.id,
                    *(
                        link.signal_id
                        for link in eligible_links
                        if link.signal_id is not None
                    ),
                }
            )
            if current_signal_ids != recorded_signals:
                _stale()

            hypotheses_by_thread: dict[UUID, list[models.Hypothesis]] = {}
            for hypothesis in locked_hypotheses:
                hypotheses_by_thread.setdefault(hypothesis.thread_id, []).append(
                    hypothesis
                )
            hypotheses_by_id = {row.id: row for row in locked_hypotheses}
            links_by_thread: dict[UUID, list[models.EvidenceLink]] = {}
            for link in links:
                if link.hypothesis_id is None:
                    _stale()
                matched_hypothesis = hypotheses_by_id.get(link.hypothesis_id)
                if matched_hypothesis is not None:
                    links_by_thread.setdefault(
                        matched_hypothesis.thread_id, []
                    ).append(link)
            profiles = [
                triage_receipt._candidate_profile(
                    thread,
                    hypotheses_by_thread.get(thread.id, []),
                    links_by_thread.get(thread.id, []),
                )
                for thread in locked_threads
            ]
            if (
                triage_matcher.candidate_profile_fingerprint(profiles)
                != receipt["candidate_profile_fingerprint"]
            ):
                _stale()

            locked_signals = triage_receipt._lock_signals(
                session, recorded_signals
            )
            if signal.id not in locked_signals:
                _stale()
            for row in locked_signals.values():
                if row.domain != team.domain:
                    _stale()
                triage_receipt._require_intake_witness(
                    session,
                    team_id=team.id,
                    signal=row,
                    as_of=request.task_as_of,
                )
            triage_receipt._validate_and_group_evidence(
                session,
                team=team,
                request=request,
                links=links,
                locked_signals=locked_signals,
            )
            manifests: list[dict[str, Any]] = []
            try:
                for signal_id in recorded_signals:
                    row = locked_signals[signal_id]
                    _, manifest = triage_receipt._load_projection(
                        session,
                        signal=row,
                        embedding_space_key=request.pins.embedding_space_key,
                        incoming=signal_id == signal.id,
                    )
                    manifests.append(manifest)
            except triage_receipt.TriageReceiptError:
                _stale()
            manifests.sort(key=lambda item: item["signal_id"])
            if (
                triage_matcher.signal_projection_fingerprint(manifests)
                != receipt["signal_projection_fingerprint"]
            ):
                _stale()
            if selected["disposition"] == "matched":
                if recorded_match is None:
                    _not_finalizable("triage_receipt_candidate_profile_invalid")
                winner_id, recorded_status = recorded_match
                selected_thread = next(
                    (row for row in locked_threads if row.id == winner_id), None
                )
                if (
                    selected_thread is None
                    or selected_thread.status != recorded_status
                    or selected_thread.team_id != team.id
                    or selected_thread.domain != team.domain
                ):
                    _stale()
                if recorded_status == "dormant":
                    selected_thread.status = "active"
                    new_team_revision = coordinator.allocate_world_memory_revision(
                        team.id
                    )
                    reactivated_at = session.scalar(select(func.clock_timestamp()))
                    if not isinstance(reactivated_at, datetime):
                        raise TaskNotFinalizable("triage_reactivation_clock_invalid")
                    if receipt_result.event_id is None:
                        raise TaskNotFinalizable("triage_assessment_receipt_missing")
                    session.add(
                        models.Event(
                            id=uuid4(),
                            task_id=task.id,
                            type="thread_reactivated",
                            payload={
                                "schema_version": 1,
                                "task_id": str(task.id),
                                "team_id": str(team.id),
                                "thread_id": str(selected_thread.id),
                                "signal_id": str(signal.id),
                                "from_status": "dormant",
                                "to_status": "active",
                                "team_revision": new_team_revision,
                                "assessment_receipt_event_id": str(
                                    receipt_result.event_id
                                ),
                            },
                            created_at=reactivated_at,
                        )
                    )
        else:
            raise TaskNotFinalizable("triage_receipt_candidate_scan_invalid")

    triage = observation.signal_triage
    disposition = models.SignalDisposition(
        id=uuid4(),
        team_id=task.team_id,
        signal_id=triage.signal_id,
        disposition=triage.disposition,
        thread_id=triage.thread_id,
        duplicate_of_signal_id=triage.duplicate_of_signal_id,
        reason_code=triage.reason_code,
        decided_by_task_id=task.id,
        identity_version=triage_identity.TRIAGE_IDENTITY_VERSION,
    )
    session.add(disposition)
    session.flush()
    return disposition


def validate_triage_replay(
    session: Session,
    *,
    task: models.Task,
    prior: models.Outcome,
    payload: dict[str, Any],
    observation: Any,
    snapshot_store: Any,
) -> Any:
    """Validate every immutable triage terminal record without re-running matching."""
    from core.task_runtime import FinalizationResult

    _validate_task_identity(task, observation.attempt, done=True)
    if snapshot_store is None or prior.observation_snapshot_ref is None:
        _not_finalizable("recorded_triage_outcome_corrupt")
    stored = snapshot_store.read(prior.observation_snapshot_ref)
    expected_bytes = state_assessment._canonical_json(payload).encode("utf-8")
    expected_ref, expected_hash = snapshot_store.put(expected_bytes)
    if stored != expected_bytes or prior.observation_snapshot_ref != expected_ref:
        _not_finalizable("task_outcome_conflict")
    if prior.observation_hash != expected_hash:
        _not_finalizable("recorded_triage_observation_hash_corrupt")

    request, signal = triage_receipt._validate_request_event(session, task)
    receipt = triage_receipt._existing_receipt(
        session, task=task, signal=signal, request=request
    )
    if receipt is None or receipt.payload is None:
        _not_finalizable("triage_assessment_receipt_missing")
    selected = receipt.payload["selected_result"]
    if (
        observation.signal_triage.signal_id != signal.id
        or not _selected_matches_observation(selected, observation.signal_triage)
    ):
        _not_finalizable("triage_observation_receipt_mismatch")
    triage_receipt._require_intake_witness(
        session, team_id=task.team_id, signal=signal, as_of=request.task_as_of
    )
    team = session.get(models.Team, task.team_id)
    if team is None:
        _not_finalizable("recorded_triage_team_missing")
    canonical = _canonical_association(session, team, signal)
    if selected["disposition"] == "duplicate":
        if canonical.canonical_signal_id != UUID(selected["duplicate_of_signal_id"]):
            _not_finalizable("recorded_triage_canonical_winner_mismatch")
    elif canonical.canonical_signal_id != signal.id:
        _not_finalizable("recorded_triage_canonical_winner_mismatch")

    if (
        prior.team_id != task.team_id
        or prior.subject_kind != "task"
        or prior.subject_id != task.id
        or prior.outcome_type != "task_execution"
        or prior.expected is not None
        or prior.recorded_by_task_id != task.id
        or prior.observation_snapshot_ref is None
        or prior.observation_hash != expected_hash
        or prior.observed_at is None
        or observation.observed_at != prior.observed_at
        or task.completed_at != prior.observed_at
    ):
        _not_finalizable("recorded_triage_outcome_corrupt")

    dispositions = list(
        session.scalars(
            select(models.SignalDisposition).where(
                models.SignalDisposition.decided_by_task_id == task.id
            )
        )
    )
    if len(dispositions) != 1:
        _not_finalizable("recorded_triage_disposition_corrupt")
    disposition = dispositions[0]
    triage = observation.signal_triage
    if (
        disposition.team_id != task.team_id
        or disposition.signal_id != triage.signal_id
        or disposition.disposition != triage.disposition
        or disposition.thread_id != triage.thread_id
        or disposition.duplicate_of_signal_id != triage.duplicate_of_signal_id
        or disposition.reason_code != triage.reason_code
        or disposition.identity_version != triage_identity.TRIAGE_IDENTITY_VERSION
    ):
        _not_finalizable("recorded_triage_disposition_mismatch")

    from core.state_assessment import _timestamp

    completed_at = _timestamp(prior.observed_at)
    expected_event_payload = {
        "schema_version": 1,
        "from_status": "running",
        "to_status": "done",
        "attempt_count": observation.attempt,
        "result_category": "success_signal_triaged",
        "failure_reason": None,
        "outcome_id": str(prior.id),
        "observation_snapshot_ref": prior.observation_snapshot_ref,
        "observation_hash": prior.observation_hash,
        "signal_id": str(triage.signal_id),
        "disposition": triage.disposition,
        "completed_at": completed_at,
    }
    events = list(
        session.scalars(
            select(models.Event).where(
                models.Event.task_id == task.id,
                models.Event.type == "task_completed",
                models.Event.payload["attempt_count"].as_integer()
                == observation.attempt,
            )
        )
    )
    if (
        len(events) != 1
        or not isinstance(events[0].payload, dict)
        or set(events[0].payload) != set(expected_event_payload)
        or type(events[0].payload.get("schema_version")) is not int
        or type(events[0].payload.get("attempt_count")) is not int
        or events[0].payload != expected_event_payload
    ):
        _not_finalizable("recorded_triage_task_completed_event_corrupt")

    reactivation_events = list(
        session.scalars(
            select(models.Event).where(
                models.Event.task_id == task.id,
                models.Event.type == "thread_reactivated",
            )
        )
    )
    should_have_reactivation = False
    winner_id: UUID | None = None
    if selected["disposition"] == "matched":
        try:
            winner_id = UUID(selected["thread_id"])
            recorded_status = _recorded_thread_status(
                receipt.payload,
                winner_id,
                error_code="recorded_triage_reactivation_mismatch",
            )
        except (KeyError, TypeError, ValueError):
            _not_finalizable("recorded_triage_reactivation_mismatch")
        should_have_reactivation = recorded_status == "dormant"

    if not should_have_reactivation:
        if reactivation_events:
            _not_finalizable("recorded_triage_reactivation_corrupt")
    else:
        if len(reactivation_events) != 1 or winner_id is None:
            _not_finalizable("recorded_triage_reactivation_corrupt")
        reactivation = reactivation_events[0]
        payload = reactivation.payload
        expected_reactivation_keys = {
            "schema_version",
            "task_id",
            "team_id",
            "thread_id",
            "signal_id",
            "from_status",
            "to_status",
            "team_revision",
            "assessment_receipt_event_id",
        }
        if (
            not isinstance(payload, dict)
            or set(payload) != expected_reactivation_keys
            or type(payload.get("schema_version")) is not int
            or payload.get("schema_version") != 1
            or type(payload.get("team_revision")) is not int
            or payload["team_revision"] <= 0
            or payload.get("task_id") != str(task.id)
            or payload.get("team_id") != str(task.team_id)
            or payload.get("thread_id") != str(winner_id)
            or payload.get("signal_id") != str(signal.id)
            or payload.get("from_status") != "dormant"
            or payload.get("to_status") != "active"
            or receipt.event_id is None
            or payload.get("assessment_receipt_event_id") != str(receipt.event_id)
        ):
            _not_finalizable("recorded_triage_reactivation_mismatch")

    return FinalizationResult(
        task_id=task.id,
        status=task.status,
        attempt_count=task.attempt_count,
        event_ids=(events[0].id,),
        outcome_id=prior.id,
        replayed=True,
    )
