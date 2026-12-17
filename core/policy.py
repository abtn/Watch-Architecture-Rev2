"""Shared TeamPolicy budget, review, and decay-rule parsing."""

import math
from dataclasses import dataclass
from datetime import timedelta
from typing import Any


class InvalidPolicyError(ValueError):
    """Raised when a TeamPolicy rule group is not validly configured."""



DECAY_ACTION_LOWER_ONE_BAND = "lower_one_band_per_window"


@dataclass(frozen=True)
class DecayPolicy:
    decay_window: timedelta
    decay_action: str


def decay_policy(rules: Any) -> DecayPolicy:
    """Parse the narrow, pinned RW-5 decay policy from TeamPolicy rules."""
    if not isinstance(rules, dict):
        raise InvalidPolicyError("invalid_team_policy_rules")
    decay = rules.get("decay")
    if not isinstance(decay, dict):
        raise InvalidPolicyError("invalid_team_policy_decay")

    allowed_keys = {"decay_window_seconds", "decay_action"}
    if set(decay) - allowed_keys:
        raise InvalidPolicyError("unsupported_team_policy_decay_key")

    seconds = decay.get("decay_window_seconds")
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise InvalidPolicyError("invalid_team_policy_decay_window")
    try:
        finite_seconds = math.isfinite(seconds)
    except OverflowError as error:
        raise InvalidPolicyError("invalid_team_policy_decay_window") from error
    if not finite_seconds or seconds <= 0:
        raise InvalidPolicyError("invalid_team_policy_decay_window")
    try:
        window = timedelta(seconds=float(seconds))
    except OverflowError as error:
        raise InvalidPolicyError("invalid_team_policy_decay_window") from error
    if window.total_seconds() <= 0:
        raise InvalidPolicyError("invalid_team_policy_decay_window")

    action = decay.get("decay_action", DECAY_ACTION_LOWER_ONE_BAND)
    if action != DECAY_ACTION_LOWER_ONE_BAND:
        raise InvalidPolicyError("unsupported_team_policy_decay_action")
    return DecayPolicy(decay_window=window, decay_action=action)


def daily_task_quota(rules: Any) -> int | None:
    """Return the Team's daily Task-start quota, or None when unlimited.

    The quota lives in rules["budgets"]["max_tasks_per_day"] and is an
    aggregate limit on successful Task starts for one Team during a UTC day.
    An absent quota preserves the existing no-limit behavior. A configured
    quota must be a non-negative integer; booleans, floats, strings, and
    negative values are invalid. This is a Task-start count, not a cost
    limit, and it is unrelated to StrategyProposal.constraints.max_tasks.
    """
    if not isinstance(rules, dict):
        raise InvalidPolicyError("invalid_team_policy_rules")
    budgets = rules.get("budgets", {})
    if not isinstance(budgets, dict):
        raise InvalidPolicyError("invalid_team_policy_budgets")
    if "max_tasks_per_day" not in budgets:
        return None
    limit = budgets["max_tasks_per_day"]
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        raise InvalidPolicyError("invalid_team_policy_daily_task_quota")
    return limit


def knowledge_item_review_interval_days(
    rules: Any, schema_version: Any
) -> int | None:
    """Read the optional D7 interval from the versioned TeamPolicy schema.

    Schema v1 remains unchanged. Schema v2 adds the optional
    review.knowledge_item_interval_days key, which has no default. The interval
    is pinned to the TeamPolicy version captured by the approval Task.
    """
    if (
        isinstance(schema_version, bool)
        or not isinstance(schema_version, int)
        or schema_version not in {1, 2}
    ):
        raise InvalidPolicyError("unsupported_team_policy_schema_version")
    if not isinstance(rules, dict):
        raise InvalidPolicyError("invalid_team_policy_rules")
    review = rules.get("review", {})
    if not isinstance(review, dict):
        raise InvalidPolicyError("invalid_team_policy_review")
    key = "knowledge_item_interval_days"
    if key not in review:
        return None
    if schema_version < 2:
        raise InvalidPolicyError("review_interval_requires_team_policy_schema_v2")
    interval = review[key]
    if isinstance(interval, bool) or not isinstance(interval, int) or interval <= 0:
        raise InvalidPolicyError("invalid_knowledge_item_review_interval")
    return interval
