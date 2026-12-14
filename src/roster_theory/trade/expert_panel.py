from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Protocol, Sequence

from roster_theory.core.errors import CoverageIncomplete
from roster_theory.core.expert_qualification import (
    MAXIMUM_WEIGHTED_AVERAGE_RANK, MINIMUM_EXPERT_PANEL_SIZE,
    PREFERRED_EXPERT_PANEL_SIZE, HistoricalQualification, best_available_experts,
)
from roster_theory.providers.inseason_experts import published_contributor_positions


class CurrentExpertLike(Protocol):
    expert_id: str
    name: str
    source_name: str
    position_updates: tuple[tuple[str, str], ...]
    latest_weekly_accuracy: tuple[tuple[str, int], ...]
    prior_weekly_accuracy: tuple[tuple[str, int], ...]


class ValueInputsLike(Protocol):
    ros_rankings: tuple[Any, ...]
    current_experts: tuple[CurrentExpertLike, ...]


@dataclass(frozen=True, slots=True)
class TradeExpertPoolMember:
    expert_id: str
    expert_name: str
    source_name: str
    weight: float


@dataclass(frozen=True, slots=True)
class TradeExpertPoolResolution:
    members: tuple[TradeExpertPoolMember, ...]
    evidence: Mapping[str, Any]


SKILL_POSITIONS = ("QB", "RB", "WR", "TE")
PREFERRED_PANEL_SIZE = PREFERRED_EXPERT_PANEL_SIZE
MINIMUM_PANEL_SIZE = MINIMUM_EXPERT_PANEL_SIZE
MAXIMUM_UPDATE_AGE = timedelta(hours=48)
LATEST_ACCURACY_WEIGHT = 0.70
PRIOR_ACCURACY_WEIGHT = 0.30


def _parse_provider_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _all_accuracy_rank(rows: Sequence[tuple[str, int]]) -> int | None:
    return dict(rows).get("ALL")


def _accuracy_score(
    expert: CurrentExpertLike,
) -> tuple[float, int | None, int | None] | None:
    latest = _all_accuracy_rank(expert.latest_weekly_accuracy)
    prior = _all_accuracy_rank(expert.prior_weekly_accuracy)
    if latest is None and prior is None:
        return None
    if latest is None:
        return float(prior), latest, prior
    if prior is None:
        return float(latest), latest, prior
    return (
        round(LATEST_ACCURACY_WEIGHT * latest + PRIOR_ACCURACY_WEIGHT * prior, 6),
        latest,
        prior,
    )


def _contributor_positions(inputs: ValueInputsLike) -> dict[str, set[str]]:
    return {
        expert_id: positions.intersection(SKILL_POSITIONS)
        for expert_id, positions in published_contributor_positions(inputs.ros_rankings).items()
    }


def select_trade_ros_panel(
    inputs: ValueInputsLike,
    now: datetime,
    *,
    league_key: str,
    qualification: Mapping[str, HistoricalQualification],
    preferred_size: int = PREFERRED_PANEL_SIZE,
    minimum_size: int = MINIMUM_PANEL_SIZE,
    maximum_update_age: timedelta = MAXIMUM_UPDATE_AGE,
) -> TradeExpertPoolResolution:
    """Choose accurate, fresh experts who actually contributed current ROS ballots."""

    if now.tzinfo is None:
        raise ValueError("Trade ROS panel selection time must be timezone-aware")
    if preferred_size < minimum_size or minimum_size < MINIMUM_PANEL_SIZE:
        raise ValueError("Trade ROS panel requires a minimum of three preferred experts")

    normalized_now = now.astimezone(timezone.utc)
    current_by_id = {expert.expert_id: expert for expert in inputs.current_experts}
    if len(current_by_id) != len(inputs.current_experts):
        raise CoverageIncomplete("Trade expert directory contains duplicate identities")
    contributor_positions = _contributor_positions(inputs)
    required_positions = set(SKILL_POSITIONS)
    audit: list[dict[str, Any]] = []
    eligible: list[tuple[float | None, CurrentExpertLike, dict[str, Any]]] = []

    for expert_id in sorted(
        contributor_positions,
        key=lambda value: (int(value) if value.isdigit() else 10**12, value),
    ):
        covered_positions = contributor_positions[expert_id]
        expert = current_by_id.get(expert_id)
        historical = qualification.get(expert_id)
        row: dict[str, Any] = {
            "expert_id": expert_id,
            "expert_name": expert.name if expert else None,
            "source_name": expert.source_name if expert else None,
            "contributor_positions": sorted(covered_positions),
            "latest_weekly_accuracy_rank": None,
            "prior_weekly_accuracy_rank": None,
            "accuracy_score": None,
            "weighted_average_rank": historical.weighted_average_rank if historical else None,
            "historical_qualification_issue": historical.issue if historical else "insufficient_historical_accuracy",
            "preferred": historical is not None and historical.issue is None,
            "weight": None,
            "status": "excluded",
            "reason": "",
        }
        if covered_positions != required_positions:
            row["reason"] = "missing_ros_position_contribution"
        elif expert is None:
            row["reason"] = "missing_current_expert_directory_identity"
        elif historical is not None and historical.issue == "invalid_historical_accuracy":
            row["reason"] = historical.issue
        else:
            score = _accuracy_score(expert)
            updates = dict(expert.position_updates)
            if any(position not in updates for position in SKILL_POSITIONS):
                row["reason"] = "missing_position_update"
            else:
                try:
                    ages = tuple(
                        normalized_now - _parse_provider_time(updates[position])
                        for position in SKILL_POSITIONS
                    )
                except ValueError:
                    row["reason"] = "invalid_position_update"
                else:
                    if any(age < timedelta(0) for age in ages):
                        row["reason"] = "future_position_update"
                    elif any(age > maximum_update_age for age in ages):
                        row["reason"] = "stale_position_update"
                    else:
                        accuracy, latest, prior = score or (
                            historical.weighted_average_rank if historical else None, None, None,
                        )
                        row.update(
                            {
                                "latest_weekly_accuracy_rank": latest,
                                "prior_weekly_accuracy_rank": prior,
                                "accuracy_score": accuracy,
                                "status": "eligible",
                                "reason": "eligible",
                            }
                        )
                        eligible.append((accuracy, expert, row))
        audit.append(row)

    selected_ids_ordered = best_available_experts(
        ((expert.expert_id, qualification.get(expert.expert_id), accuracy)
         for accuracy, expert, _ in eligible),
        preferred_size=preferred_size, minimum_size=minimum_size,
    )
    available_by_id = {expert.expert_id: (accuracy, expert, row)
                       for accuracy, expert, row in eligible}
    selected = [available_by_id[expert_id] for expert_id in selected_ids_ordered]
    if not selected:
        raise CoverageIncomplete(
            "Trade ROS has no usable published expert ballots; independent market "
            "evidence must remain labeled separately"
        )

    weight = 1.0 / len(selected)
    selected_ids = {expert.expert_id for _, expert, _ in selected}
    members = tuple(
        TradeExpertPoolMember(
            expert_id=expert.expert_id,
            expert_name=expert.name,
            source_name=expert.source_name,
            weight=weight,
        )
        for _, expert, _ in selected
    )
    for row in audit:
        if row["expert_id"] in selected_ids:
            row["status"] = "selected"
            row["reason"] = ("preferred_historical_accuracy" if row["preferred"]
                             else "next_best_available_to_fill_minimum")
            row["weight"] = weight
        elif row["status"] == "eligible":
            row["status"] = "excluded"
            row["reason"] = ("below_selection_cutoff" if row["preferred"]
                             else "fallback_not_needed")

    fallback_ids = [row["expert_id"] for row in audit
                    if row["expert_id"] in selected_ids and not row["preferred"]]
    limitations = []
    if fallback_ids:
        limitations.append("Preferred expert shortage: next-best available ROS publishers fill the minimum")
    if len(members) < minimum_size:
        limitations.append(f"Only {len(members)} usable publishers exist; minimum {minimum_size} is unavailable")

    evidence: Mapping[str, Any] = {
        "schema_version": "roster-theory.trade-ros-panel/v1",
        "product": "TRADE ASSISTANT",
        "league_key": league_key,
        "selected_at": normalized_now.isoformat(),
        "status": "DEGRADED" if limitations else "READY",
        "selection_method": "preferred_history_then_next_best_available_ros_publishers",
        "preferred_size": preferred_size,
        "minimum_size": minimum_size,
        "minimum_met": len(members) >= minimum_size,
        "fallback_expert_ids": fallback_ids,
        "limitations": limitations,
        "maximum_weighted_average_rank": MAXIMUM_WEIGHTED_AVERAGE_RANK,
        "maximum_update_age_hours": maximum_update_age.total_seconds() / 3600.0,
        "accuracy_weights": {
            "latest_weekly_accuracy": LATEST_ACCURACY_WEIGHT,
            "prior_weekly_accuracy": PRIOR_ACCURACY_WEIGHT,
        },
        "required_positions": list(SKILL_POSITIONS),
        "weighting_method": "equal_after_accuracy_selection",
        "members": [asdict(member) for member in members],
        "candidates": audit,
        "market_ecr_remains_independent": True,
        "sleeper_write_performed": False,
    }
    return TradeExpertPoolResolution(members=members, evidence=evidence)
