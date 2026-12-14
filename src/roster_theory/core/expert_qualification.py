"""Historical qualification shared by the three assistant ranking workflows."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from math import isfinite


HISTORY_WEIGHTS = (8, 15, 21, 26, 30)
MAXIMUM_WEIGHTED_AVERAGE_RANK = 20
MINIMUM_HISTORICAL_SEASONS = 2
MINIMUM_EXPERT_PANEL_SIZE = 3
PREFERRED_EXPERT_PANEL_SIZE = 10


@dataclass(frozen=True)
class HistoricalQualification:
    weighted_average_rank: float | None
    issue: str | None


def best_available_experts(
    candidates: Iterable[tuple[str, HistoricalQualification | None, float | None]],
    *,
    preferred_size: int = PREFERRED_EXPERT_PANEL_SIZE,
    minimum_size: int = MINIMUM_EXPERT_PANEL_SIZE,
) -> tuple[str, ...]:
    """Prefer qualified history, then fill the minimum with actual available experts.

    Callers verify identity, publication, horizon and usable ballots first. A
    fallback never changes an expert's historical qualification. A true shortage
    returns the available panel so the caller can disclose limited confidence.
    """
    if minimum_size < MINIMUM_EXPERT_PANEL_SIZE or preferred_size < minimum_size:
        raise ValueError("Expert panels prefer at least the minimum of three experts")
    ranked = []
    for expert_id, history, current_accuracy in candidates:
        if history is not None and history.issue == "invalid_historical_accuracy":
            continue
        average = history.weighted_average_rank if history else None
        score = average if average is not None else current_accuracy
        if score is not None and (not isfinite(score) or score < 1):
            continue
        preferred = history is not None and history.issue is None
        ranked.append((not preferred, score if score is not None else float("inf"),
                       str(expert_id)))
    ranked.sort()
    qualified = [expert_id for fallback, _, expert_id in ranked if not fallback]
    selected = qualified[:preferred_size]
    if len(selected) < minimum_size:
        selected.extend(expert_id for fallback, _, expert_id in ranked if fallback
                        and expert_id not in selected)
        selected = selected[:minimum_size]
    return tuple(selected)


def qualify_expert(
    annual_ranks: Iterable[tuple[int, int]],
    years: Sequence[int],
) -> HistoricalQualification:
    weights = dict(zip(years, HISTORY_WEIGHTS, strict=True))
    observed = {}
    for year, rank in annual_ranks:
        if year not in weights:
            continue
        if year in observed or isinstance(rank, bool) or not isinstance(rank, int) or rank < 1:
            return HistoricalQualification(None, "invalid_historical_accuracy")
        observed[year] = rank
    denominator = sum(weights[year] for year in observed)
    numerator = sum(weights[year] * rank for year, rank in observed.items())
    average = numerator / denominator if denominator else None
    if len(observed) < MINIMUM_HISTORICAL_SEASONS:
        issue = "insufficient_historical_accuracy"
    elif numerator > denominator * MAXIMUM_WEIGHTED_AVERAGE_RANK:
        issue = "historical_rank_above_quality_cutoff"
    else:
        issue = None
    return HistoricalQualification(average, issue)
