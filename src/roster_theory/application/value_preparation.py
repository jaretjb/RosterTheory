from __future__ import annotations

import csv
import json
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from collections.abc import Callable
from typing import Any, Mapping, Sequence

from roster_theory.core.errors import (
    CoverageIncomplete,
    IdentityIncomplete,
    ScheduleIncomplete,
    UnsupportedScoring,
)
from roster_theory.core.identity import reconcile_identities
from roster_theory.core.models import Projection, RankObservation
from roster_theory.core.provenance import AnalysisManifest
from roster_theory.core.projections import (
    currently_inactive,
    projection_coverage_issue,
    projection_is_estimated,
    projection_is_usable,
    reconcile_current_inactive_omissions,
)
from roster_theory.core.replacement import positional_waiver_baselines
from roster_theory.core.forecast_scoring import OPTIONAL_FORECAST_STATS
from roster_theory.providers.sleeper_scoring_rules import SLEEPER_LINEAR_RULES
from roster_theory.providers.projection_scoring import (
    SCORING_CONTRACT_VERSION, WEEKLY_ESTIMATE_POLICY_VERSION,
)
from roster_theory.providers.formats import RankingFormat, ranking_format, validate_provider_scope
from roster_theory.fantasypros import FantasyProsClient
from roster_theory.providers.cache import (
    DailyRequestBudget,
    atomic_write_json,
    cache_key,
    is_fresh,
)
from roster_theory.providers.fantasypros import (
    FantasyProsIdentity,
    NewsRecord,
    ProjectionDataset,
    RankingDataset,
    normalize_news,
    normalize_scored_projections,
    normalize_rankings,
)
from roster_theory.inseason.boards import (
    ESTIMATED_VALUE_WARNING,
    ProjectionCurve,
    SelectedRank,
    ValueBoard,
    ValuationGap,
    aggregate_selected_ranks,
    build_projection_curves,
    build_value_board,
    scoped_board_universe,
    valuation_gaps,
)
from roster_theory.application.board_evidence import export_board_evidence
from roster_theory.core.call_plan import CallPlan, PlannedCall, build_call_plan
from roster_theory.inseason.horizons import (
    EARLY_SEASON_DRAFT_ANCHOR,
    BallotExclusion,
    DualHorizonPlayer,
    LongTermPlayer,
    SeasonStageDecision,
    SnapshotDatum,
    WeeklyPlayerSignal,
    choose_season_stage,
    compose_horizon_views,
    filter_ros_ballots,
)
from roster_theory.application.horizon_evidence import (
    capture_prospective_snapshot,
    load_draft_anchor,
)
from roster_theory.providers.inseason_experts import CurrentExpert, normalize_current_experts
from roster_theory.application.schedule import load_schedule
from roster_theory.storage.request_gate import pace_request, reserve_requests


POSITION_MINIMUMS: Mapping[str, int] = {"QB": 25, "RB": 60, "WR": 60, "TE": 20}
SPECIAL_TEAM_POSITIONS = ("K", "DST")


@dataclass(frozen=True, slots=True)
class ValueWeek:
    week: int


@dataclass(frozen=True, slots=True)
class ValueSnapshot:
    """Factual in-season inputs supplied by a feature's own snapshot workflow."""

    league_key: str
    captured_at: datetime
    ranking_horizon: str
    league: Any
    players: tuple[Any, ...]
    weeks: tuple[ValueWeek, ...]
    owner_by_player: tuple[tuple[str, str], ...]
    valuation_player_ids: tuple[str, ...]
    manifest: AnalysisManifest
    player_exclusions: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class ValueRefresh:
    snapshot: ValueSnapshot
    call_plan: CallPlan
    output_path: Path
    schedule_path: Path | None
    schedule_captured_at: str | None = None
    schedule_fresh: bool | None = None
    schedule_age_seconds: int | None = None
_NFL_TEAM_ALIASES: Mapping[str, str] = {
    "JAC": "JAX",
    "OAK": "LV",
    "SD": "LAC",
    "STL": "LAR",
    "WSH": "WAS",
}


@dataclass(frozen=True, slots=True)
class SkillProjectionScoringCapability:
    supported_skill_settings: tuple[str, ...]
    out_of_scope_settings: tuple[tuple[str, str], ...]
    projection_limited_settings: tuple[tuple[str, str], ...]
    unsupported_settings: tuple[str, ...]
    optional_forecast_settings: tuple[str, ...] = ()


def classify_skill_projection_scoring(
    scoring: Mapping[str, Any] | Sequence[tuple[str, float]],
) -> SkillProjectionScoringCapability:
    values = dict(scoring)
    nonzero = {
        str(setting)
        for setting, multiplier in values.items()
        if float(multiplier or 0.0) != 0.0
    }
    catalogue = {rule.setting: rule for rule in SLEEPER_LINEAR_RULES}
    skill_positions = set(POSITION_MINIMUMS)
    out_of_scope = tuple((setting, "/".join(catalogue[setting].positions) + " scoring")
                         for setting in sorted(nonzero.intersection(catalogue))
                         if not skill_positions.intersection(catalogue[setting].positions))
    skill_rules = {setting: catalogue[setting] for setting in nonzero.intersection(catalogue)
                   if skill_positions.intersection(catalogue[setting].positions)}
    optional = tuple(sorted(setting for setting, rule in skill_rules.items()
                            if all(rule.statistic in OPTIONAL_FORECAST_STATS[position]
                                   for position in skill_positions.intersection(rule.positions))))
    supported = tuple(sorted(skill_rules.keys() - set(optional)))
    unsupported = tuple(sorted(nonzero - catalogue.keys()))
    return SkillProjectionScoringCapability(
        supported_skill_settings=supported,
        out_of_scope_settings=out_of_scope,
        projection_limited_settings=(),
        unsupported_settings=unsupported,
        optional_forecast_settings=optional,
    )


def validate_skill_projection_scoring(
    scoring: Mapping[str, Any] | Sequence[tuple[str, float]],
) -> SkillProjectionScoringCapability:
    capability = classify_skill_projection_scoring(scoring)
    if capability.unsupported_settings:
        raise UnsupportedScoring(
            "League scoring has unsupported skill projection categories: "
            + ", ".join(capability.unsupported_settings)
        )
    return capability


@dataclass(frozen=True, slots=True)
class ExpertPoolMember:
    expert_id: str
    expert_name: str
    source_name: str
    weight: float


@dataclass(frozen=True, slots=True)
class ExpertPoolResolution:
    members: tuple[ExpertPoolMember, ...]
    evidence: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class BoardRefreshResult:
    refresh: Any
    selected_raw: ValueBoard
    selected_final: ValueBoard
    market: ValueBoard
    selected_ranks: tuple[SelectedRank, ...]
    gaps: tuple[ValuationGap, ...]
    call_plan: CallPlan
    output_path: Path
    identity_matches: int
    required_players: int
    stage: SeasonStageDecision
    horizon_views: tuple[DualHorizonPlayer, ...]
    prospective_snapshot_path: Path
    weekly_projections: tuple[Projection, ...]
    weekly_rankings: tuple[RankObservation, ...] = ()
    ros_rankings: tuple[RankObservation, ...] = ()
    expert_pool: tuple[ExpertPoolMember, ...] = ()
    expert_pool_evidence: Mapping[str, Any] | None = None
    current_experts: tuple[CurrentExpert, ...] = ()
    missing_rostered_player_ids: tuple[str, ...] = ()
    ranking_format: RankingFormat | None = None
    source_evidence: tuple[Mapping[str, Any], ...] = ()
    news_coverage: Mapping[str, Any] | None = None
    weekly_market_rankings: tuple[RankObservation, ...] = ()


@dataclass(frozen=True, slots=True)
class ValueInputs:
    weekly_rankings: tuple[RankingDataset, ...]
    ros_rankings: tuple[RankingDataset, ...]
    projection_sets: tuple[ProjectionDataset, ...]
    current_experts: tuple[CurrentExpert, ...]
    news: tuple[NewsRecord, ...]
    call_plan: CallPlan
    source_evidence: tuple[Mapping[str, Any], ...] = ()
    news_coverage: Mapping[str, Any] | None = None


def _ros_market_is_complete(datasets: Sequence[RankingDataset]) -> bool:
    return len(datasets) >= len(POSITION_MINIMUMS) and all(
        any(
            dataset.complete_horizon
            and dataset.horizon == "ROS"
            and sum(
                row.position == position and row.position_rank is not None
                for row in dataset.observations
            )
            >= minimum
            for dataset in datasets
        )
        for position, minimum in POSITION_MINIMUMS.items()
    )


def load_expert_pool(
    path: str | Path,
) -> tuple[ExpertPoolMember, ...]:
    with Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
        rows = tuple(csv.DictReader(handle))
    members = tuple(
        ExpertPoolMember(
            expert_id=str(row["expert_id"]),
            expert_name=str(row["expert_name"]),
            source_name=str(row["source_name"]),
            weight=float(row["weight"]),
        )
        for row in rows
    )
    if not members or abs(sum(member.weight for member in members) - 1.0) > 1e-6:
        raise ValueError("In-season expert pool weights must sum to one")
    return members


def default_inseason_expert_pool_path(league_key: str, season: int) -> Path:
    return (
        Path("data")
        / "manual"
        / "policies"
        / league_key
        / str(season)
        / "inseason_experts.csv"
    )


def _read_budget(path: Path) -> DailyRequestBudget:
    if not path.exists():
        return DailyRequestBudget()
    return DailyRequestBudget.from_json(json.loads(path.read_text(encoding="utf-8")))


def _cache_record(path: Path, maximum_age: timedelta, now: datetime) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        captured = datetime.fromisoformat(str(value["captured_at"]))
        if is_fresh(captured, maximum_age, now=now) and isinstance(value.get("payload"), dict):
            return value
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return None
    return None


def resolve_draft_anchor(
    league_key: str,
    league_id: str,
    *,
    path: str | Path | None = None,
    updated_at: str | None = None,
    season: int | None = None,
) -> tuple[Path, str]:
    if path is None and season is None:
        raise ValueError("Season is required when resolving a default Draft anchor")
    target = Path(
        path or Path(f"data/exports/league_boards_{season}") / f"{league_key}_board.csv"
    )
    if not target.exists():
        raise CoverageIncomplete(
            f"Week 1 Draft anchor is missing for league {league_key}: {target}"
        )
    if path is not None and updated_at is not None and season is None:
        return target, updated_at

    metadata_path = target.with_name(f"{league_key}_metadata.json")
    if not metadata_path.exists():
        raise CoverageIncomplete(
            f"Week 1 Draft anchor metadata is missing for league {league_key}: {metadata_path}"
        )
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CoverageIncomplete(
            f"Week 1 Draft anchor metadata is unreadable for league {league_key}"
        ) from exc
    if str(metadata.get("league_key") or "") != league_key:
        raise CoverageIncomplete("Week 1 Draft anchor metadata has the wrong league key")
    if str(metadata.get("league_id") or "") != league_id:
        raise CoverageIncomplete("Week 1 Draft anchor metadata has the wrong league ID")
    if season is not None and str(metadata.get("season")) != str(season):
        raise CoverageIncomplete("Week 1 Draft anchor metadata has the wrong or missing season")
    source_time = updated_at or str(metadata.get("generated_at") or "")
    if not source_time:
        raise CoverageIncomplete("Week 1 Draft anchor metadata has no generated timestamp")
    try:
        datetime.fromisoformat(source_time)
    except ValueError as exc:
        raise CoverageIncomplete(
            "Week 1 Draft anchor metadata has an invalid generated timestamp"
        ) from exc
    return target, source_time


def _input_calls(
    season: int,
    week: int,
    weeks: Sequence[int],
    cache_dir: Path,
    now: datetime,
    budget: DailyRequestBudget,
    ranking_positions: Sequence[str] = tuple(POSITION_MINIMUMS),
    weekly_ranking_max_age: timedelta = timedelta(hours=12),
    ros_ranking_max_age: timedelta = timedelta(hours=24),
    ros_experts_max_age: timedelta = timedelta(hours=12),
    scoring: str = "HALF",
) -> tuple[CallPlan, dict[str, Path], dict[str, dict[str, Any]]]:
    calls: list[PlannedCall] = []
    paths: dict[str, Path] = {}
    cached: dict[str, dict[str, Any]] = {}
    definitions: list[tuple[str, str, dict[str, Any], timedelta]] = []
    for position in ranking_positions:
        definitions.append(
            (
                f"rankings_{position.lower()}",
                f"/nfl/{season}/consensus-rankings",
                {"position": position, "scoring": scoring, "week": week, "experts": "show"},
                weekly_ranking_max_age,
            )
        )
    ros_positions = (
        tuple(ranking_positions)
        if week >= 2
        else tuple(position for position in ranking_positions if position == "DST")
    )
    if ros_positions:
        for position in ros_positions:
            definitions.append(
                (
                    f"ros_rankings_{position.lower()}",
                    f"/nfl/{season}/consensus-rankings",
                    {
                        "position": position,
                        "scoring": scoring,
                        "type": "ROS",
                        "experts": "show",
                    },
                    ros_ranking_max_age,
                )
            )
        if week >= 2:
            definitions.append(
                (
                    "ros_experts",
                    f"/nfl/{season}/rankings/experts",
                    {"ranking_type": "ros", "details": "experts"},
                    ros_experts_max_age,
                )
            )
    definitions.append(
        (
            "material_news",
            "/nfl/news",
            {"limit": 100},
            timedelta(hours=1),
        )
    )
    for projection_week in weeks:
        definitions.append(
            (
                f"projections_{projection_week}",
                f"/nfl/{season}/projections",
                {"position": "ALL", "scoring": scoring, "week": projection_week},
                timedelta(hours=12),
            )
        )
    for name, endpoint, parameters, maximum_age in definitions:
        path = cache_dir / f"{cache_key(endpoint, parameters)}.json"
        record = _cache_record(path, maximum_age, now)
        paths[name] = path
        if record is not None:
            cached[name] = record
        calls.append(
            PlannedCall(
                name=name,
                provider="FantasyPros",
                endpoint=endpoint,
                parameters=tuple(sorted(parameters.items())),
                fresh_cache_hit=record is not None,
            )
        )
    return build_call_plan(calls, budget), paths, cached


def _fetch_value_inputs(
    snapshot_result: Any,
    *,
    client: FantasyProsClient,
    cache_dir: Path,
    budget_path: Path,
    ranking_positions: Sequence[str] = tuple(POSITION_MINIMUMS),
    weekly_ranking_max_age: timedelta = timedelta(hours=12),
    ros_ranking_max_age: timedelta = timedelta(hours=24),
    ros_experts_max_age: timedelta = timedelta(hours=12),
) -> ValueInputs:
    snapshot = snapshot_result.snapshot
    format_evidence = ranking_format(dict(snapshot.league.scoring), getattr(snapshot.league, "roster_positions", ()))
    scoring_code = format_evidence.scoring
    now = datetime.now(timezone.utc)
    budget = _read_budget(budget_path)
    weeks = tuple(week.week for week in snapshot.weeks)
    plan, cache_paths, cached = _input_calls(
        snapshot.league.season,
        snapshot.manifest.current_week,
        weeks,
        cache_dir,
        now,
        budget,
        ranking_positions,
        weekly_ranking_max_age,
        ros_ranking_max_age,
        ros_experts_max_age,
        scoring=scoring_code,
    )
    if plan.fantasypros_calls:
        reserve_requests(budget_path, plan.fantasypros_calls)
    values: dict[str, dict[str, Any]] = dict(cached)
    for call in plan.calls:
        if call.fresh_cache_hit:
            continue
        pace_request(budget_path)
        parameters = dict(call.parameters)
        observed_at = datetime.now(timezone.utc).isoformat()
        if call.name.startswith("rankings_") or call.name.startswith("ros_rankings_"):
            payload = client.consensus_rankings(snapshot.league.season, **parameters)
        elif call.name == "ros_experts":
            payload = client.ranking_experts(snapshot.league.season, **parameters)
        elif call.name == "material_news":
            payload = client.news(**parameters)
        else:
            payload = client.projections(snapshot.league.season, **parameters)
        captured_at = datetime.now(timezone.utc).isoformat()
        record = {"captured_at": observed_at, "fetched_at": captured_at, "payload": payload}
        atomic_write_json(cache_paths[call.name], record)
        values[call.name] = record

    ranking_datasets: list[RankingDataset] = []
    for position in ranking_positions:
        name = f"rankings_{position.lower()}"
        record = values[name]
        validate_provider_scope(record["payload"], season=snapshot.league.season, scoring=scoring_code)
        dataset = normalize_rankings(
            record["payload"],
            requested_horizon="WEEKLY",
            board_source="market",
            captured_at=datetime.fromisoformat(record["captured_at"]),
            endpoint=f"/nfl/{snapshot.league.season}/consensus-rankings",
            parameters={"position": position, "scoring": scoring_code, "week": snapshot.manifest.current_week, "experts": "show"},
        )
        if dataset.horizon != "WEEKLY" or dataset.week != snapshot.manifest.current_week:
            raise CoverageIncomplete("FantasyPros rankings did not return the active weekly horizon")
        status = "hit" if name in cached else "miss"
        ranking_datasets.append(replace(dataset, stamp=replace(dataset.stamp, cache_status=status)))

    ros_datasets: list[RankingDataset] = []
    current_experts: tuple[CurrentExpert, ...] = ()
    news = normalize_news(values["material_news"]["payload"])
    ros_positions = (
        tuple(ranking_positions)
        if snapshot.manifest.current_week >= 2
        else tuple(position for position in ranking_positions if position == "DST")
    )
    if ros_positions:
        for position in ros_positions:
            name = f"ros_rankings_{position.lower()}"
            record = values[name]
            validate_provider_scope(record["payload"], season=snapshot.league.season, scoring=scoring_code)
            dataset = normalize_rankings(
                record["payload"],
                requested_horizon="ROS",
                board_source="market",
                captured_at=datetime.fromisoformat(record["captured_at"]),
                endpoint=f"/nfl/{snapshot.league.season}/consensus-rankings",
                parameters={
                    "position": position,
                    "scoring": scoring_code,
                    "type": "ROS",
                    "experts": "show",
                },
            )
            status = "hit" if name in cached else "miss"
            ros_datasets.append(
                replace(dataset, stamp=replace(dataset.stamp, cache_status=status))
            )
        if snapshot.manifest.current_week >= 2:
            current_experts = normalize_current_experts(values["ros_experts"]["payload"])

    scoring = dict(snapshot.league.scoring)
    projection_datasets: list[ProjectionDataset] = []
    for week in weeks:
        name = f"projections_{week}"
        record = values[name]
        payload = record["payload"]
        # Ranking scope remains exact. Projection points are independently
        # calculated from raw stats, so the provider's point label may differ.
        dataset = normalize_scored_projections(
            payload,
            scoring_settings=scoring, season=snapshot.league.season, week=week,
            league_id=snapshot.league.league_id,
            captured_at=datetime.fromisoformat(record["captured_at"]),
            endpoint=f"/nfl/{snapshot.league.season}/projections",
            parameters={"position": "ALL", "scoring": scoring_code, "week": week},
        )
        status = "hit" if name in cached else "miss"
        projection_datasets.append(replace(dataset, stamp=replace(dataset.stamp, cache_status=status)))
    return ValueInputs(
        weekly_rankings=tuple(ranking_datasets),
        ros_rankings=tuple(ros_datasets),
        projection_sets=tuple(projection_datasets),
        current_experts=current_experts,
        news=news,
        call_plan=plan,
        source_evidence=tuple({
            "name": call.name, "endpoint": call.endpoint,
            "parameters": dict(call.parameters),
            "declared_scoring": (
                values[call.name]["payload"].get("scoring")
                if call.name.startswith("projections_") else None
            ),
            "projection_points_method": (
                "RAW_STATS_LEAGUE_SCORED"
                if call.name.startswith("projections_") else None
            ),
            "projection_scoring_contract": (
                SCORING_CONTRACT_VERSION if call.name.startswith("projections_") else None
            ),
            "projection_estimate_policy": (
                WEEKLY_ESTIMATE_POLICY_VERSION if call.name.startswith("projections_") else None
            ),
            "captured_at": values[call.name]['captured_at'],
            "fetched_at": values[call.name].get('fetched_at'),
            "cache_status": 'hit' if call.fresh_cache_hit else 'miss',
            "payload_hash": cache_key('payload', values[call.name]['payload']),
            "maximum_age_seconds": int((
                timedelta(hours=1) if call.name == 'material_news' else
                ros_experts_max_age if call.name == 'ros_experts' else
                ros_ranking_max_age if call.name.startswith('ros_rankings_') else
                weekly_ranking_max_age if call.name.startswith('rankings_') else
                timedelta(hours=12)
            ).total_seconds()),
        } for call in plan.calls),
        news_coverage={
            'scope': 'FINITE_GLOBAL_FEED', 'limit': 100, 'records': len(news),
            'captured_at': values['material_news']['captured_at'],
            'per_player_complete': False,
            'limitation': 'A recent global feed is not complete per-player news coverage; absence is not an all-clear.',
        },
    )


def _identity_map(
    sleeper_players: Sequence[Any],
    identities: Sequence[FantasyProsIdentity],
    overrides: Mapping[str, str] | None = None,
) -> tuple[dict[str, str], int]:
    unique_identities: dict[str, FantasyProsIdentity] = {}
    for identity in identities:
        existing = unique_identities.get(identity.fantasypros_id)
        if existing is None or len(identity.external_ids) > len(existing.external_ids):
            unique_identities[identity.fantasypros_id] = identity
    source_rows = []
    for identity in unique_identities.values():
        # Provider-local numeric IDs are different namespaces. Prefix the
        # FantasyPros value so coincidentally equal Sleeper IDs cannot become
        # false exact matches; only shared external IDs may bridge providers.
        row = {"fantasypros_id": f"fp:{identity.fantasypros_id}"}
        row.update(dict(identity.external_ids))
        source_rows.append(row)
    target_rows = []
    for player in sleeper_players:
        row = {"sleeper_id": player.player_id}
        row.update(dict(player.external_ids))
        target_rows.append(row)
    report = reconcile_identities(
        source_rows,
        target_rows,
        source_id_field="fantasypros_id",
        target_id_field="sleeper_id",
        shared_id_fields=("yahoo", "sportradar"),
    )
    if report.ambiguous:
        raise IdentityIncomplete("FantasyPros identities contain ambiguous exact-ID matches")
    resolved = {
        match.source_id.removeprefix("fp:"): match.target_id
        for match in report.matches
    }
    sleeper_by_id = {player.player_id: player for player in sleeper_players}
    claimed_sleeper_ids = set(resolved.values())
    for fantasypros_id, sleeper_id in tuple(sorted(resolved.items())):
        identity = unique_identities[fantasypros_id]
        if identity.position.upper().replace("DEF", "DST") != "DST":
            continue
        player = sleeper_by_id[sleeper_id]
        source_team = _normalize_nfl_team(identity.nfl_team)
        target_team = _normalize_nfl_team(player.nfl_team)
        target_positions = {
            str(position).upper().replace("DEF", "DST")
            for position in player.positions
        }
        if not source_team or source_team != target_team or "DST" not in target_positions:
            raise IdentityIncomplete(
                "FantasyPros DST exact-ID match has mismatched team identity: "
                f"{fantasypros_id}/{sleeper_id}"
            )
    for fantasypros_id, identity in sorted(unique_identities.items()):
        if fantasypros_id in resolved:
            continue
        if identity.position.upper().replace("DEF", "DST") != "DST":
            continue
        source_team = _normalize_nfl_team(identity.nfl_team)
        if not source_team:
            continue
        candidates = tuple(
            sorted(
                player.player_id
                for player in sleeper_players
                if "DST"
                in {
                    str(position).upper().replace("DEF", "DST")
                    for position in player.positions
                }
                and _normalize_nfl_team(player.nfl_team) == source_team
            )
        )
        if len(candidates) > 1:
            raise IdentityIncomplete(
                "FantasyPros DST team identity is ambiguous: "
                f"{fantasypros_id}/{source_team}/" + ",".join(candidates)
            )
        if not candidates:
            continue
        sleeper_id = candidates[0]
        if sleeper_id in claimed_sleeper_ids:
            raise IdentityIncomplete(
                "FantasyPros DST team identity conflicts with an existing match: "
                f"{fantasypros_id}/{sleeper_id}"
            )
        resolved[fantasypros_id] = sleeper_id
        claimed_sleeper_ids.add(sleeper_id)
    for fantasypros_id, sleeper_id in sorted((overrides or {}).items()):
        identity = unique_identities.get(fantasypros_id)
        player = sleeper_by_id.get(sleeper_id)
        if identity is None and player is None:
            continue
        if identity is None or player is None:
            raise IdentityIncomplete(
                f"In-season identity override is only present on one provider: "
                f"{fantasypros_id}/{sleeper_id}"
            )
        existing = resolved.get(fantasypros_id)
        if existing is not None and existing != sleeper_id:
            raise IdentityIncomplete(
                f"In-season identity override conflicts with exact-ID match: "
                f"{fantasypros_id}/{existing}/{sleeper_id}"
            )
        resolved[fantasypros_id] = sleeper_id
    return resolved, len(resolved)


def _normalize_nfl_team(value: str | None) -> str:
    team = str(value or "").strip().upper()
    return _NFL_TEAM_ALIASES.get(team, team)


def load_inseason_identity_overrides(
    path: str | Path,
) -> dict[str, str]:
    target = Path(path)
    if not target.exists():
        return {}
    with target.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = tuple(csv.DictReader(handle))
    required = {"fantasypros_id", "sleeper_id", "player_name", "team", "position", "evidence"}
    if rows and not required.issubset(rows[0]):
        raise ValueError("In-season identity override CSV has incomplete columns")
    result: dict[str, str] = {}
    for row in rows:
        fantasypros_id = str(row.get("fantasypros_id") or "").strip()
        sleeper_id = str(row.get("sleeper_id") or "").strip()
        if not fantasypros_id or not sleeper_id or not str(row.get("evidence") or "").strip():
            raise ValueError("In-season identity overrides require both IDs and evidence")
        if fantasypros_id in result and result[fantasypros_id] != sleeper_id:
            raise ValueError(f"Conflicting in-season identity override: {fantasypros_id}")
        result[fantasypros_id] = sleeper_id
    return result


def _canonical_rank(
    observation: RankObservation,
    identity_map: Mapping[str, str],
    *,
    retain_unmatched_slot: bool = False,
    horizon: str = "WEEKLY-PROXY",
) -> RankObservation | None:
    player_id = identity_map.get(observation.player_id)
    if player_id is None and retain_unmatched_slot:
        player_id = f"fp:{observation.player_id}"
    elif player_id is None:
        return None
    return replace(
        observation,
        player_id=player_id,
        horizon=horizon,
        overall_rank=None,
    )


def _required_market_universe(
    snapshot_result: Any,
    market_rows: Sequence[RankObservation],
    *,
    require_all_rostered: bool = False,
) -> tuple[
    tuple[RankObservation, ...],
    dict[str, str],
    dict[str, str],
    dict[str, int],
    tuple[str, ...],
]:
    snapshot = snapshot_result.snapshot
    by_id = {row.player_id: row for row in market_rows}
    players = {player.player_id: player for player in snapshot.players}
    owned = dict(snapshot.owner_by_player)
    missing_rostered = sorted(
        player_id
        for player_id in owned
        if player_id in set(getattr(snapshot, "valuation_player_ids", getattr(snapshot, "tradeable_player_ids", ())))
        and player_id not in by_id
    )
    if missing_rostered and require_all_rostered:
        raise CoverageIncomplete(
            "Active ownership board does not cover rostered skill players: "
            + ", ".join(missing_rostered)
        )
    required_counts: dict[str, int] = {}
    for position, minimum in POSITION_MINIMUMS.items():
        rostered_ranks = [
            int(by_id[player_id].position_rank or 0)
            for player_id in owned
            if player_id in by_id and by_id[player_id].position == position
        ]
        required_counts[position] = max([minimum, *rostered_ranks])
    required_rows: list[RankObservation] = []
    curve_positions: dict[str, str] = {}
    for position, cutoff in required_counts.items():
        rows = sorted(
            (
                row
                for row in market_rows
                if row.position == position
                and row.position_rank is not None
                and row.position_rank <= cutoff
            ),
            key=lambda row: float(row.position_rank or 0),
        )
        ranks = [int(row.position_rank or 0) for row in rows]
        if len(ranks) != len(set(ranks)):
            raise CoverageIncomplete(f"Duplicate {position} ECR ranks")
        if require_all_rostered and ranks != list(range(1, cutoff + 1)):
            raise CoverageIncomplete(
                f"Mapped {position} ECR is not contiguous through rank {cutoff}"
            )
        required_rows.extend(rows)
        curve_positions.update((row.player_id, position) for row in rows)
    board_positions = {
        player_id: position
        for player_id, position in curve_positions.items()
        if not player_id.startswith("fp:")
    }
    if any(player_id not in players for player_id in board_positions):
        raise IdentityIncomplete("Required ranking universe is absent from Sleeper players")
    return (
        tuple(required_rows),
        board_positions,
        curve_positions,
        required_counts,
        tuple(missing_rostered),
    )


def _canonical_projections(
    datasets: Sequence[ProjectionDataset],
    identity_map: Mapping[str, str],
    required_positions: Mapping[str, str],
    bye_by_team: Mapping[str, int],
    sleeper_players: Mapping[str, Any],
    allowed_positions: Sequence[str] = tuple(POSITION_MINIMUMS),
    *,
    current_week: int | None = None,
) -> tuple[tuple[Projection, ...], dict[str, str], dict[str, tuple[str, ...]]]:
    by_player_week: dict[tuple[str, int], Projection] = {}
    candidate_positions: dict[str, str] = {}
    weeks = tuple(int(dataset.week or 0) for dataset in datasets)
    current_week = current_week if current_week is not None else min(weeks, default=None)
    for dataset in datasets:
        identity_by_id = {
            identity.fantasypros_id: identity for identity in dataset.identities
        }
        for projection in dataset.projections:
            player_id = identity_map.get(projection.player_id, f"fp:{projection.player_id}")
            identity = identity_by_id.get(projection.player_id)
            position = identity.position if identity is not None else ""
            position = "DST" if position == "DEF" else position
            if position in set(allowed_positions) and dataset.week is not None:
                if (player_id, dataset.week) in by_player_week:
                    raise CoverageIncomplete(
                        f"Duplicate canonical projection for {player_id} Week {dataset.week}"
                    )
                candidate_positions[player_id] = position
                by_player_week[(player_id, dataset.week)] = replace(
                    projection, player_id=player_id
                )
    result: list[Projection] = []
    complete_positions: dict[str, str] = {}
    warning_map: dict[str, tuple[str, ...]] = {}
    for player_id, position in sorted(candidate_positions.items()):
        team = (
            sleeper_players[player_id].nfl_team
            if player_id in sleeper_players
            else None
        )
        rows: list[Projection] = []
        missing_weeks: list[int] = []
        for week in weeks:
            projection = by_player_week.get((player_id, week))
            if projection is not None:
                rows.append(projection)
            elif bye_by_team.get(str(team)) == week:
                rows.append(
                    Projection(
                        player_id=player_id,
                        horizon="WEEKLY",
                        week=week,
                        raw_stats=(),
                        league_points=0.0,
                        source="Audited NFL bye",
                        coverage_status="verified_bye_zero",
                    )
                )
            else:
                missing_weeks.append(week)
        if missing_weeks:
            warning_map[player_id] = tuple(
                f"FantasyPros omitted non-bye Week {week}; projection unavailable"
                for week in missing_weeks
            )
            rows.extend(
                Projection(
                    player_id=player_id,
                    horizon="WEEKLY",
                    week=week,
                    raw_stats=(),
                    league_points=0.0,
                    source="FantasyPros source omission",
                    coverage_status="source_omission_zero",
                )
                for week in missing_weeks
            )
        result.extend(rows)
        complete_positions[player_id] = position
    absent_required = sorted(set(required_positions) - set(complete_positions))
    for player_id in tuple(absent_required):
        player = sleeper_players.get(player_id)
        if player is None or not currently_inactive(player):
            continue
        position = required_positions[player_id]
        result.extend(
            Projection(
                player_id=player_id,
                horizon="WEEKLY",
                week=week,
                raw_stats=(),
                league_points=0.0,
                source=(
                    "Audited NFL bye" if bye_by_team.get(str(player.nfl_team)) == week
                    else f"Sleeper {player.injury_status or 'inactive'} status"
                    if week == current_week else "FantasyPros source omission"
                ),
                coverage_status=(
                    "verified_bye_zero" if bye_by_team.get(str(player.nfl_team)) == week
                    else "known_inactive_zero" if week == current_week else "source_omission_zero"
                ),
            )
            for week in weeks
        )
        complete_positions[player_id] = position
        warning_map[player_id] = (
            f"Sleeper {player.injury_status or 'inactive'} status applies only to Week {current_week}; "
            "missing future projections do not establish absence",
        )
    absent_required = sorted(set(required_positions) - set(complete_positions))
    for player_id in absent_required:
        complete_positions[player_id] = required_positions[player_id]
        player = sleeper_players.get(player_id)
        bye_week = bye_by_team.get(str(player.nfl_team)) if player is not None else None
        if any(week != bye_week for week in weeks):
            warning_map[player_id] = ("No FantasyPros projection identity for non-bye weeks; unavailable, not zero",)
        result.extend(Projection(
            player_id=player_id, horizon="WEEKLY", week=week, raw_stats=(),
            league_points=0.0,
            source="Audited NFL bye" if week == bye_week else "FantasyPros source omission",
            coverage_status="verified_bye_zero" if week == bye_week else "source_omission_zero",
        ) for week in weeks)
    for index, row in enumerate(result):
        player = sleeper_players.get(row.player_id)
        if player is not None and bye_by_team.get(str(player.nfl_team)) == row.week:
            if row.league_points != 0:
                warning_map[row.player_id] = (*warning_map.get(row.player_id, ()),
                    f"Week {row.week}: provider forecast conflicts with audited bye; bye takes precedence")
            result[index] = replace(
                row, raw_stats=(), league_points=0.0, source="Audited NFL bye",
                coverage_status="verified_bye_zero",
            )
    normalized = reconcile_current_inactive_omissions(
        tuple(sleeper_players.values()), current_week, tuple(result)
    ) if current_week is not None else tuple(result)
    for row in normalized:
        issue = projection_coverage_issue(row, current_week=current_week, allow_estimate=True)
        if issue is not None:
            warning_map[row.player_id] = (*warning_map.get(row.player_id, ()),
                                          f"Week {row.week}: {issue}")
        elif projection_is_estimated(row):
            warning_map[row.player_id] = (*warning_map.get(row.player_id, ()),
                f"Week {row.week}: estimated from available league-scored stats; "
                f"missing {row.coverage_status.partition(':')[2]}")
    return normalized, complete_positions, warning_map


def _build_provider_projection_curves(
    canonical_projections: Sequence[Projection],
    distribution_positions: Mapping[str, str],
    *,
    required_counts: Mapping[str, int],
    expected_weeks: Sequence[int],
    current_week: int | None = None,
):
    """Build rank-slot curves from the provider distribution, not board identities.

    Provider-only identifiers intentionally remain here: they supply an
    authoritative projection slot even when the current Sleeper directory cannot
    map them to a roster/value-board player. Board construction applies the
    separate mapped-player boundary later.
    """

    return build_projection_curves(
        canonical_projections,
        distribution_positions,
        required_counts=required_counts,
        expected_weeks=expected_weeks,
        current_week=current_week,
        allow_partial=True,
        allow_estimates=True,
    )


def _estimated_curve_positions(
    curves: Sequence[ProjectionCurve], projections: Sequence[Projection],
) -> frozenset[str]:
    estimated_ids = {
        row.player_id for row in projections if projection_is_estimated(row)
    }
    return frozenset(
        curve.position for curve in curves
        if any(player_id in estimated_ids for player_id, _ in curve.raw_player_points)
    )


def _raw_rank_ordinals(selected: Sequence[SelectedRank]) -> dict[str, int]:
    result: dict[str, int] = {}
    for position in sorted({row.position for row in selected}):
        rows = sorted(
            (row for row in selected if row.position == position),
            key=lambda row: (
                row.raw_position_rank if row.raw_position_rank is not None else float("inf"),
                row.market_position_rank,
                row.player_id,
            ),
        )
        result.update((row.player_id, rank) for rank, row in enumerate(rows, 1))
    return result


def _draft_selected_ranks(
    selected_rows: Sequence[RankObservation],
    market_rows: Sequence[RankObservation],
) -> tuple[SelectedRank, ...]:
    selected_by_id = {row.player_id: row for row in selected_rows}
    if set(selected_by_id) != {row.player_id for row in market_rows}:
        raise CoverageIncomplete("Final Draft selected and market anchors differ")
    position_rank: dict[str, int] = {}
    for position in POSITION_MINIMUMS:
        rows = sorted(
            (row for row in selected_rows if row.position == position),
            key=lambda row: (float(row.position_rank or float("inf")), row.player_id),
        )
        position_rank.update((row.player_id, rank) for rank, row in enumerate(rows, 1))
    overall_rank = {
        row.player_id: rank
        for rank, row in enumerate(
            sorted(
                (row for row in selected_rows if row.overall_rank is not None),
                key=lambda row: (float(row.overall_rank or float("inf")), row.player_id),
            ),
            1,
        )
    }
    return tuple(
        SelectedRank(
            player_id=market.player_id,
            position=market.position,
            raw_position_rank=selected_by_id[market.player_id].position_rank,
            raw_overall_rank=selected_by_id[market.player_id].overall_rank,
            final_position_rank=position_rank[market.player_id],
            final_overall_rank=overall_rank.get(market.player_id),
            market_position_rank=int(market.position_rank or 0),
            market_overall_rank=(
                int(market.overall_rank) if market.overall_rank is not None else None
            ),
            dispersion=None,
            contributor_weight=1.0,
            contributions=(),
            omissions=(),
            shrinkage_to_ecr=0.0,
        )
        for market in sorted(market_rows, key=lambda row: row.player_id)
    )


def refresh_value_boards(
    league_key: str,
    *,
    refresh_snapshot: Callable[..., Any],
    retag_snapshot: Callable[[Any, str], Any],
    save_snapshot: Callable[[Any, Path], None],
    default_expert_pool_resolver: Callable[[ValueInputs, datetime, str, int], ExpertPoolResolution] | None = None,
    output_root: str | Path = "data/exports/inseason",
    snapshot_filename: str = "snapshot.json",
    evidence_product: str = "IN-SEASON PREPARATION",
    valuation_warning: str = "Valuation gaps are informational signals",
    config_path: str | Path | None = None,
    expert_pool_path: str | Path | None = None,
    cache_dir: str | Path | None = None,
    budget_path: str | Path = "data/cache/trade/fantasypros/daily_budget.json",
    output_path: str | Path | None = None,
    fantasypros_client: FantasyProsClient | None = None,
    draft_anchor_path: str | Path | None = None,
    draft_anchor_updated_at: str | None = None,
    identity_override_path: str | Path | None = None,
    include_special_teams: bool = False,
    weekly_ranking_max_age: timedelta = timedelta(hours=12),
    ros_ranking_max_age: timedelta = timedelta(hours=24),
    ros_experts_max_age: timedelta = timedelta(hours=12),
    expert_pool_resolver: Callable[
        [ValueInputs, datetime], ExpertPoolResolution
    ] | None = None,
    require_all_rostered_market_coverage: bool = False,
    expert_input_resolver: Callable[..., ValueInputs] | None = None,
    selected_rank_aggregator: Callable[..., tuple[SelectedRank, ...]] | None = None,
    weekly_rank_aggregator: Callable[..., tuple[RankObservation, ...]] | None = None,
    allow_partial_expert_panels: bool = False,
    minimum_selected_ros_ballots: int = 2,
) -> BoardRefreshResult:
    if (isinstance(minimum_selected_ros_ballots, bool)
            or not isinstance(minimum_selected_ros_ballots, int)
            or minimum_selected_ros_ballots < 1):
        raise ValueError('Selected ROS ballot minimum must be a positive integer')
    # During Week 1 the final Draft boards own long-term value. The current
    # weekly feed is still fetched below, but only as a separate signal.
    refresh = refresh_snapshot(
        league_key,
        config_path=config_path,
        ranking_horizon=EARLY_SEASON_DRAFT_ANCHOR,
        include_special_team_identities=include_special_teams,
    )
    snapshot = refresh.snapshot
    scoring_capability = validate_skill_projection_scoring(snapshot.league.scoring)
    format_evidence = ranking_format(dict(snapshot.league.scoring), getattr(snapshot.league, "roster_positions", ()))
    cache_dir = Path(cache_dir) if cache_dir is not None else Path(f"data/cache/trade/fantasypros/{snapshot.league.season}")
    identity_override_path = identity_override_path or f"config/inseason_identity_overrides_{snapshot.league.season}.csv"
    ranking_positions = (
        (*POSITION_MINIMUMS, *SPECIAL_TEAM_POSITIONS)
        if include_special_teams
        else tuple(POSITION_MINIMUMS)
    )
    client = fantasypros_client or FantasyProsClient(
        before_retry=lambda: (
            reserve_requests(Path(budget_path), 1), pace_request(Path(budget_path))
        )
    )
    inputs = _fetch_value_inputs(
        refresh,
        client=client,
        cache_dir=Path(cache_dir),
        budget_path=Path(budget_path),
        ranking_positions=ranking_positions,
        weekly_ranking_max_age=weekly_ranking_max_age,
        ros_ranking_max_age=ros_ranking_max_age,
        ros_experts_max_age=ros_experts_max_age,
    )
    if expert_input_resolver is not None:
        inputs = expert_input_resolver(inputs, snapshot, client, Path(cache_dir),
                                       Path(budget_path), datetime.now(timezone.utc))
    all_identities = tuple(
        identity
        for dataset in (
            *inputs.weekly_rankings,
            *inputs.ros_rankings,
            *inputs.projection_sets,
        )
        for identity in dataset.identities
    )
    identity_map, identity_matches = _identity_map(
        snapshot.players,
        all_identities,
        load_inseason_identity_overrides(identity_override_path),
    )
    weekly_market_rows = tuple(
        mapped
        for dataset in inputs.weekly_rankings
        for row in dataset.observations
        if (mapped := _canonical_rank(row, identity_map, retain_unmatched_slot=True)) is not None
    )
    weekly_selected_rows = weekly_market_rows
    if weekly_rank_aggregator is not None:
        weekly_ballots = tuple(mapped for dataset in inputs.weekly_rankings
            for row in dataset.contributor_observations
            if (mapped := _canonical_rank(row, identity_map, retain_unmatched_slot=True)) is not None)
        weekly_selected_rows = weekly_rank_aggregator(weekly_market_rows, weekly_ballots)
    weekly_only_supported = (
        allow_partial_expert_panels and snapshot.manifest.current_week >= 2
        and weekly_rank_aggregator is not None
        and any(row.position in POSITION_MINIMUMS for row in weekly_selected_rows)
    )
    if expert_pool_resolver is None and expert_pool_path is None:
        if default_expert_pool_resolver is None:
            raise ValueError("An in-season expert-panel selector is required")
        dynamic_resolution = default_expert_pool_resolver(
            inputs,
            datetime.now(timezone.utc),
            league_key,
            snapshot.league.season,
        )
        pool = tuple(
            ExpertPoolMember(
                expert_id=member.expert_id,
                expert_name=member.expert_name,
                source_name=member.source_name,
                weight=member.weight,
            )
            for member in dynamic_resolution.members
        )
        pool_resolution = ExpertPoolResolution(
            members=pool,
            evidence=dict(dynamic_resolution.evidence),
        )
    elif expert_pool_resolver is None:
        pool = load_expert_pool(
            expert_pool_path
        )
        if len(pool) < 2:
            raise CoverageIncomplete(
                "Selected-expert ROS board requires at least two fresh experts"
            )
        pool_resolution = ExpertPoolResolution(
            members=pool,
            evidence={
                "status": "READY" if len(pool) >= 3 else "DEGRADED",
                "selection_method": "configured_expert_pool",
                "preferred_size": 3,
                "minimum_size": 2,
                "members": [asdict(member) for member in pool],
            },
        )
    else:
        pool_resolution = expert_pool_resolver(inputs, datetime.now(timezone.utc))
        pool = pool_resolution.members
        if (not pool and not weekly_only_supported) or (
            pool and abs(sum(member.weight for member in pool) - 1.0) > 1e-6
        ):
            raise CoverageIncomplete(
                "Resolved in-season expert pool must be non-empty and sum to one"
            )
    weights = {member.expert_id: member.weight for member in pool}
    fresh_ros_ballots: tuple[RankObservation, ...] = ()
    selected_ros_complete = False
    market_ros_complete = False
    freshness_exclusions: tuple[BallotExclusion, ...] = ()
    if snapshot.manifest.current_week >= 2:
        updates = {
            (expert.expert_id, position): updated_at
            for expert in inputs.current_experts
            for position, updated_at in expert.position_updates
            if expert.expert_id in weights
        }
        raw_ballots = tuple(
            row
            for dataset in inputs.ros_rankings
            for row in dataset.contributor_observations
            if row.expert_id in weights and row.horizon.upper() == "ROS"
        )
        freshness = filter_ros_ballots(
            raw_ballots,
            updates,
            inputs.news,
            now=datetime.now(timezone.utc),
        )
        fresh_ros_ballots = freshness.eligible
        freshness_exclusions = freshness.exclusions
        contributor_counts = {
            position: len(
                {
                    str(row.expert_id)
                    for row in fresh_ros_ballots
                    if row.position == position
                }
            )
            for position in POSITION_MINIMUMS
        }
        selected_ros_complete = all(count >= minimum_selected_ros_ballots
                                    for count in contributor_counts.values())
        market_ros_complete = _ros_market_is_complete(inputs.ros_rankings)
        if selected_rank_aggregator is not None and not selected_ros_complete and not allow_partial_expert_panels:
            raise CoverageIncomplete("Selected ROS expert ballots do not cover every required position "
                                     "after freshness/news checks; market or Draft ranks cannot substitute")
    stage = choose_season_stage(
        snapshot.manifest.current_week,
        selected_ros_fresh=selected_ros_complete,
        selected_ros_complete=selected_ros_complete,
        market_ros_fresh=market_ros_complete,
        market_ros_complete=market_ros_complete,
    )
    if (allow_partial_expert_panels and snapshot.manifest.current_week >= 2
            and not selected_ros_complete and market_ros_complete
            and (any(count >= minimum_selected_ros_ballots for count in contributor_counts.values())
                 or weekly_only_supported)):
        has_ros_panel = any(count >= minimum_selected_ros_ballots for count in contributor_counts.values())
        stage = SeasonStageDecision(
            mode='ROS', selected_source=('available fresh selected-expert ROS panels'
                                         if has_ros_panel else 'selected-expert ROS unavailable'),
            market_source='fresh complete market ROS ECR', usable=True, review_required=True,
            reasons=(('Partial selected-expert position coverage; unsupported player ranks stay unavailable'
                      if has_ros_panel else
                      'Selected-expert ROS coverage unavailable; only supported weekly evidence is usable'),))
    if not stage.usable:
        raise CoverageIncomplete("; ".join(stage.reasons))
    panel_limitations = tuple(pool_resolution.evidence.get("limitations", ()))
    if panel_limitations:
        stage = replace(stage, review_required=True,
                        reasons=(*stage.reasons, *panel_limitations))
    if stage.mode == 'ROS' and any(count == 1 for count in contributor_counts.values()):
        stage = replace(stage, review_required=True, reasons=(*stage.reasons,
            'Selected ROS includes single-publisher positions; contributor agreement is unavailable'))

    resolved_anchor_path, resolved_anchor_updated_at = None, None
    draft_selected, draft_market = (), ()
    if stage.mode != "ROS":
        resolved_anchor_path, resolved_anchor_updated_at = resolve_draft_anchor(
            league_key, snapshot.league.league_id, season=snapshot.league.season,
            path=draft_anchor_path, updated_at=draft_anchor_updated_at,
        )
        draft_selected, draft_market = load_draft_anchor(
            resolved_anchor_path, updated_at=resolved_anchor_updated_at,
            scope={"STD": "skills_standard", "HALF": "skills_half_ppr", "PPR": "skills_ppr"}[format_evidence.scoring],
            scoring=format_evidence.scoring,
        )
    known_ids = {player.player_id for player in snapshot.players}
    draft_selected = tuple(
        row
        if row.player_id in known_ids or row.player_id.startswith("fp:")
        else replace(row, player_id=f"fp:draft-sleeper-{row.player_id}")
        for row in draft_selected
    )
    draft_market = tuple(
        row
        if row.player_id in known_ids or row.player_id.startswith("fp:")
        else replace(row, player_id=f"fp:draft-sleeper-{row.player_id}")
        for row in draft_market
    )
    if stage.mode == "ROS":
        canonical_ros_rows = tuple(
            mapped
            for dataset in inputs.ros_rankings
            for row in dataset.observations
            if (
                mapped := _canonical_rank(
                    row,
                    identity_map,
                    retain_unmatched_slot=True,
                    horizon="ROS",
                )
            )
            is not None
        )
        market_rows = canonical_ros_rows
    else:
        canonical_ros_rows = tuple(
            mapped
            for dataset in inputs.ros_rankings
            for row in dataset.observations
            if (
                mapped := _canonical_rank(
                    row,
                    identity_map,
                    retain_unmatched_slot=True,
                    horizon="ROS",
                )
            )
            is not None
        )
        market_rows = draft_market
    (
        required_market,
        positions,
        curve_positions,
        required_counts,
        missing_rostered_player_ids,
    ) = _required_market_universe(
        refresh,
        market_rows,
        require_all_rostered=require_all_rostered_market_coverage,
    )
    required_ids = set(curve_positions)
    if stage.mode == "ROS":
        contributor_rows = tuple(
            mapped
            for row in fresh_ros_ballots
            if (
                mapped := _canonical_rank(
                    row,
                    identity_map,
                    retain_unmatched_slot=True,
                    horizon="ROS",
                )
            )
            is not None
            and mapped.player_id in required_ids
        )
        selected_ranks = (selected_rank_aggregator or aggregate_selected_ranks)(
            required_market,
            contributor_rows,
            weights,
            horizon="ROS",
        )
    else:
        selected_anchor_rows = tuple(
            row for row in draft_selected if row.player_id in required_ids
        )
        selected_ranks = _draft_selected_ranks(selected_anchor_rows, required_market)

    if snapshot.ranking_horizon != stage.mode:
        snapshot = retag_snapshot(snapshot, stage.mode)
        snapshot_path = (
            Path(output_root)
            / league_key
            / snapshot.manifest.analysis_id
            / snapshot_filename
        )
        save_snapshot(snapshot, snapshot_path)
        refresh = replace(refresh, snapshot=snapshot, output_path=snapshot_path)
    if refresh.schedule_path is None:
        raise ScheduleIncomplete("In-season refresh did not record the schedule artifact path")
    schedule = load_schedule(
        refresh.schedule_path, expected_season=snapshot.league.season
    )
    player_by_id = {player.player_id: player for player in snapshot.players}
    projection_required_positions = dict(positions)
    if not require_all_rostered_market_coverage:
        projection_required_positions.update(
            {
                player_id: next(
                    position
                    for position in POSITION_MINIMUMS
                    if position in {
                        "DST" if item.upper() == "DEF" else item.upper()
                        for item in player_by_id[player_id].positions
                    }
                )
                for player_id in missing_rostered_player_ids
                if player_id in player_by_id
                and player_by_id[player_id].active is False
                and any(
                    position in {
                        "DST" if item.upper() == "DEF" else item.upper()
                        for item in player_by_id[player_id].positions
                    }
                    for position in POSITION_MINIMUMS
                )
            }
        )
    canonical_projections, distribution_positions, projection_warnings = _canonical_projections(
        inputs.projection_sets,
        identity_map,
        projection_required_positions,
        dict(schedule.bye_weeks),
        player_by_id,
        ranking_positions,
        current_week=snapshot.manifest.current_week,
    )
    weeks = tuple(week.week for week in snapshot.weeks)
    curves = _build_provider_projection_curves(
        canonical_projections,
        distribution_positions,
        required_counts=required_counts,
        expected_weeks=weeks,
        current_week=snapshot.manifest.current_week,
    )
    estimated_curve_positions = _estimated_curve_positions(curves, canonical_projections)
    for player_id, position in positions.items():
        if position in estimated_curve_positions:
            projection_warnings[player_id] = (
                *projection_warnings.get(player_id, ()), ESTIMATED_VALUE_WARNING,
            )
    if format_evidence.warnings:
        projection_warnings = {
            player_id: (*projection_warnings.get(player_id, ()), *format_evidence.warnings)
            for player_id in positions
        }
    raw_points = {pid: points for curve in curves for pid, points in curve.raw_player_points
                  if pid in positions}
    baselines = positional_waiver_baselines(
        (player_by_id[player_id] for player_id in raw_points),
        dict(snapshot.owner_by_player),
        raw_points,
        positions=POSITION_MINIMUMS,
        depth=1,
    )
    replacement = {position: baseline.points for position, baseline in baselines.items()}
    requested_player_count = len(positions) + len(missing_rostered_player_ids)
    positions, exclusions = scoped_board_universe(
        positions,
        ({row.player_id: row.final_position_rank for row in selected_ranks},
         _raw_rank_ordinals(selected_ranks),
         {row.player_id: int(row.position_rank or 0) for row in required_market}),
        curves, replacement,
    )
    exclusions = tuple(sorted((*exclusions, *((pid, "MISSING_MARKET_RANK") for pid in missing_rostered_player_ids))))
    selected_final = build_value_board(
        board_id="selected_final",
        excluded_players=exclusions,
        horizon=stage.mode,
        position_ranks={
            row.player_id: row.final_position_rank
            for row in selected_ranks
            if row.player_id in positions
        },
        positions=positions,
        curves=curves,
        replacement_baselines=replacement,
        player_warnings=projection_warnings,
        stamps=tuple(
            dataset.stamp
            for dataset in (
                *inputs.weekly_rankings,
                *inputs.ros_rankings,
                *inputs.projection_sets,
            )
        ),
    )
    selected_raw = build_value_board(
        board_id="selected_raw",
        excluded_players=exclusions,
        horizon=stage.mode,
        position_ranks={
            player_id: rank
            for player_id, rank in _raw_rank_ordinals(selected_ranks).items()
            if player_id in positions
        },
        positions=positions,
        curves=curves,
        replacement_baselines=replacement,
        player_warnings=projection_warnings,
        stamps=tuple(
            dataset.stamp
            for dataset in (
                *inputs.weekly_rankings,
                *inputs.ros_rankings,
                *inputs.projection_sets,
            )
        ),
    )
    market = build_value_board(
        board_id="market",
        excluded_players=exclusions,
        horizon=stage.mode,
        position_ranks={
            row.player_id: int(row.position_rank or 0)
            for row in required_market
            if row.player_id in positions
        },
        positions=positions,
        curves=curves,
        replacement_baselines=replacement,
        player_warnings=projection_warnings,
        stamps=tuple(
            dataset.stamp
            for dataset in (
                *inputs.weekly_rankings,
                *inputs.ros_rankings,
                *inputs.projection_sets,
            )
        ),
    )
    gaps = valuation_gaps(selected_final, market)
    weekly_by_id = {
        row.player_id: row
        for row in weekly_selected_rows
        if row.player_id in positions
    }
    current_projection = {
        row.player_id: row
        for row in canonical_projections
        if row.week == snapshot.manifest.current_week and row.player_id in positions
    }
    bye_by_team = dict(schedule.bye_weeks)
    long_term_updated_at = (
        max(dataset.stamp.captured_at for dataset in inputs.ros_rankings).isoformat()
        if stage.mode == "ROS" and inputs.ros_rankings
        else resolved_anchor_updated_at
    )
    freshness_warnings: dict[str, tuple[str, ...]] = {}
    for player_id in sorted(
        {
            row.player_id
            for row in freshness_exclusions
            if row.player_id is not None
        }
    ):
        conflicts = tuple(
            sorted(
                f"Selected ROS ballot {row.expert_id}/{row.position} invalidated: newer material news"
                for row in freshness_exclusions
                if row.player_id == player_id
            )
        )
        freshness_warnings[player_id] = conflicts
    horizon_views = compose_horizon_views(
        tuple(
            LongTermPlayer(
                player_id=row.player_id,
                position=row.position,
                position_rank=row.position_rank,
                value=row.reconciled_vorp,
                source=stage.selected_source,
                updated_at=long_term_updated_at,
            )
            for row in selected_final.players
        ),
        tuple(
            WeeklyPlayerSignal(
                player_id=player_id,
                position=position,
                week=snapshot.manifest.current_week,
                position_rank=(
                    int(weekly_by_id[player_id].position_rank or 0)
                    if player_id in weekly_by_id
                    else None
                ),
                projected_points=(
                    current_projection[player_id].league_points
                    if player_id in current_projection and projection_is_usable(
                        current_projection[player_id], current_week=snapshot.manifest.current_week,
                        allow_estimate=True,
                    )
                    else None
                ),
                matchup_adjustment=0.0,
                source="FantasyPros current-week ECR and league-scored projection",
                updated_at=max(
                    (
                        dataset.stamp.captured_at.isoformat()
                        for dataset in (
                            *inputs.weekly_rankings,
                            *(
                                dataset
                                for dataset in inputs.projection_sets
                                if dataset.week == snapshot.manifest.current_week
                            ),
                        )
                    ),
                    default=snapshot.captured_at.isoformat(),
                ),
                bye=bye_by_team.get(str(player_by_id[player_id].nfl_team))
                == snapshot.manifest.current_week,
                warnings=(
                    *projection_warnings.get(player_id, ()),
                    *freshness_warnings.get(player_id, ()),
                ),
            )
            for player_id, position in positions.items()
        ),
    )
    target = Path(
        output_path
        or Path(output_root)
        / league_key
        / snapshot.manifest.analysis_id
        / "value_boards.json"
    )
    prospective_target = target.with_name("prospective_horizon_snapshot.json")
    prospective_data: list[SnapshotDatum] = []
    for row in horizon_views:
        prospective_data.extend(
            (
                SnapshotDatum(
                    kind="long_term_rank",
                    player_id=row.player_id,
                    position=row.position,
                    value=row.long_term_rank,
                    source=row.long_term_source,
                    published_at=row.long_term_updated_at,
                ),
                SnapshotDatum(
                    kind="long_term_value",
                    player_id=row.player_id,
                    position=row.position,
                    value=row.long_term_value,
                    source=row.long_term_source,
                    published_at=row.long_term_updated_at,
                ),
            )
        )
        if row.current_updated_at is not None:
            prospective_data.extend(
                (
                    SnapshotDatum(
                        kind="current_rank",
                        player_id=row.player_id,
                        position=row.position,
                        value=row.current_rank,
                        source=row.current_source or "CURRENT_SIGNAL",
                        published_at=row.current_updated_at,
                    ),
                    SnapshotDatum(
                        kind="current_adjusted_points",
                        player_id=row.player_id,
                        position=row.position,
                        value=row.current_adjusted_points,
                        source=row.current_source or "CURRENT_SIGNAL",
                        published_at=row.current_updated_at,
                    ),
                )
            )
    capture_prospective_snapshot(
        prospective_target,
        product=evidence_product,
        season=snapshot.league.season,
        week=snapshot.manifest.current_week,
        cutoff=datetime.now(timezone.utc),
        mode=stage.mode,
        data=tuple(prospective_data),
    )
    projection_scope_mismatches = tuple(
        f"{dataset.week}:{dataset.scoring}"
        for dataset in inputs.projection_sets
        if dataset.scoring != format_evidence.scoring
    )
    projection_scope_warnings = (
        (
            "FantasyPros projection week:declared-scoring differs from requested "
            f"{format_evidence.scoring} ({', '.join(projection_scope_mismatches)}); "
            "raw stats were scored under league rules and unscorable rows are unavailable"
        ),
    ) if projection_scope_mismatches else ()
    estimated_rows = sum(projection_is_estimated(row) for row in canonical_projections)
    export_board_evidence(
        target,
        product=evidence_product,
        selected_ranks=selected_ranks,
        selected_raw=selected_raw,
        selected=selected_final,
        market=market,
        gaps=gaps,
        manifest_id=snapshot.manifest.analysis_id,
        warnings=(
            *format_evidence.warnings,
            *panel_limitations,
            *projection_scope_warnings,
            *(
                (f"{estimated_rows} weekly projection rows use estimates from available league-scored "
                 "stats; omitted scoring fields were not proven zero. Check player warnings before acting.",)
                if estimated_rows else ()
            ),
            f"{stage.mode} owns long-term value; CURRENT_SIGNAL remains separate",
            "CURRENT_SIGNAL weekly ranks/projections remain separate and do not change ownership value",
            valuation_warning,
            f"Usable value-board rows: {len(positions)}/{requested_player_count}; {len(exclusions)} excluded",
        ),
        additional_evidence={
            "season_stage": asdict(stage),
            "horizon_views": [asdict(row) for row in horizon_views],
            "expert_pool_selection": dict(pool_resolution.evidence),
            "ballot_freshness_exclusions": [
                asdict(row) for row in freshness_exclusions
            ],
            "scoring_capability": asdict(scoring_capability),
            "ranking_format": asdict(format_evidence),
            "source_evidence": inputs.source_evidence,
            "estimated_projection_rows": estimated_rows,
            "estimated_curve_positions": sorted(estimated_curve_positions),
            "news_coverage": inputs.news_coverage,
            "missing_rostered_player_ids": list(missing_rostered_player_ids),
            "draft_anchor": {
                "league_key": league_key,
                "league_id": snapshot.league.league_id,
                "path": str(resolved_anchor_path) if resolved_anchor_path else None,
                "updated_at": resolved_anchor_updated_at,
            },
            "blend_enabled": False,
        },
    )
    return BoardRefreshResult(
        refresh=refresh,
        selected_raw=selected_raw,
        selected_final=selected_final,
        market=market,
        selected_ranks=selected_ranks,
        gaps=gaps,
        call_plan=inputs.call_plan,
        output_path=target,
        identity_matches=identity_matches,
        required_players=requested_player_count,
        stage=stage,
        horizon_views=horizon_views,
        prospective_snapshot_path=prospective_target,
        weekly_projections=canonical_projections,
        weekly_rankings=weekly_selected_rows,
        weekly_market_rankings=weekly_market_rows,
        ros_rankings=canonical_ros_rows,
        expert_pool=pool,
        expert_pool_evidence=dict(pool_resolution.evidence),
        current_experts=inputs.current_experts,
        missing_rostered_player_ids=missing_rostered_player_ids,
        ranking_format=format_evidence,
        source_evidence=inputs.source_evidence,
        news_coverage=inputs.news_coverage,
    )


def value_board_summary(result: BoardRefreshResult) -> dict[str, Any]:
    largest = sorted(result.gaps, key=lambda row: (-abs(row.value_gap), row.player_id))[:10]
    player_by_id = {
        player.player_id: player for player in result.refresh.snapshot.players
    }
    owner_by_player = dict(result.refresh.snapshot.owner_by_player)
    estimated_rows = sum(
        projection_is_estimated(row) for row in getattr(result, "weekly_projections", ())
    )
    return {
        "ranking_format": asdict(result.ranking_format) if getattr(result, "ranking_format", None) else None,
        "league": result.refresh.snapshot.league_key,
        "horizon": result.selected_final.horizon,
        "season_stage": asdict(result.stage),
        "current_signal_players": len(result.horizon_views),
        "blend_enabled": False,
        "prospective_snapshot_path": str(result.prospective_snapshot_path),
        "selected_board": result.selected_final.board_id,
        "market_board": result.market.board_id,
        "boards_complete": (not estimated_rows and result.selected_final.complete and result.market.complete
                            and not result.selected_final.excluded_players
                            and not result.refresh.snapshot.player_exclusions),
        "included_rows_complete": result.selected_final.complete and result.market.complete,
        "required_players": result.required_players,
        "covered_players": len(result.selected_final.players),
        "excluded_players": list(result.selected_final.excluded_players),
        "coverage_status": "PARTIAL" if estimated_rows or result.selected_final.excluded_players or result.refresh.snapshot.player_exclusions else "COMPLETE",
        "estimated_projection_rows": estimated_rows,
        "projection_estimate_warning": (
            "Ownership values use estimates from available league-scored statistics; "
            "missing scoring fields were not assumed to be verified zeros."
            if estimated_rows else None
        ),
        "snapshot_player_exclusions": list(result.refresh.snapshot.player_exclusions),
        "identity_matches": result.identity_matches,
        "missing_rostered_player_ids": list(
            getattr(result, "missing_rostered_player_ids", ())
        ),
        "selected_experts": [
            {"expert_id": member.expert_id, "name": member.expert_name, "weight": member.weight}
            for member in getattr(result, "expert_pool", ())
        ],
        "expert_pool_status": (
            getattr(result, "expert_pool_evidence", None) or {}
        ).get("status"),
        "call_plan": {
            "total": len(result.call_plan.calls),
            "fantasypros_calls": result.call_plan.fantasypros_calls,
            "cache_hits": result.call_plan.cache_hits,
            "fantasypros_remaining_after_plan": result.call_plan.fantasypros_remaining_after_plan,
        },
        "largest_absolute_gaps": [
            {
                "player_id": row.player_id,
                "player_name": player_by_id[row.player_id].name,
                "nfl_team": player_by_id[row.player_id].nfl_team,
                "fantasy_roster_id": owner_by_player.get(row.player_id),
                "signal": row.signal,
                "value_gap": round(row.value_gap, 3),
                "rank_gap": row.rank_gap,
            }
            for row in largest
        ],
        "recommendation_generated": False,
        "sleeper_write_performed": False,
        "output_path": str(result.output_path),
    }
