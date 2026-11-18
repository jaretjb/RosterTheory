from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from roster_theory.core.call_plan import CallPlan, PlannedCall, build_call_plan
from roster_theory.core.errors import StaleData
from roster_theory.core.provenance import canonical_json
from roster_theory.core.run_contract import manifest_summary, record_run, revalidate_snapshot, run_footer, validate_sources
from roster_theory.providers.cache import DailyRequestBudget, is_fresh
from roster_theory.providers.sleeper import SleeperAdapter
from roster_theory.sleeper import (
    SleeperClient,
    find_league_config,
    load_owner_config,
    resolve_league_policy_path,
)
from roster_theory.waiver.evaluation import (
    WaiverEvaluation,
    evaluate_waiver,
    parse_waiver_evaluation_inputs,
    save_waiver_evaluation,
)
from roster_theory.waiver.policy import (
    apply_waiver_policy,
    emerging_role_signal_strength,
    evaluation_options_for_policy,
    load_waiver_policy,
)
from roster_theory.waiver.priority import (
    WaiverPriorityWeights,
    build_waiver_priority_scores,
)
from roster_theory.waiver.search import (
    AFFIRMATIVE_LABELS,
    _evaluation_sort_key,
    WaiverSearch,
    save_waiver_search,
    search_waiver_candidates,
    waiver_readiness,
    waiver_evaluation_ready,
    weekly_skill_streamers,
)
from roster_theory.waiver.snapshot import (
    WaiverSnapshot,
    build_waiver_snapshot,
    save_waiver_snapshot,
)
from roster_theory.waiver.weekly import load_plan_policy, load_availability, format_weekly_plan


@dataclass(frozen=True, slots=True)
class WaiverRefreshResult:
    snapshot: WaiverSnapshot
    call_plan: CallPlan
    output_path: Path


@dataclass(frozen=True, slots=True)
class EnteredWaiverEvaluationResult:
    evaluation: WaiverEvaluation
    refresh: WaiverRefreshResult
    output_path: Path
    input_path: Path
    run_manifest: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class WaiverSearchResult:
    search: WaiverSearch
    refresh: WaiverRefreshResult
    output_path: Path
    input_path: Path
    run_manifest: Mapping[str, Any] | None = None
    performance: Mapping[str, Any] | None = None


def _news_freshness(inputs, now):
    coverage = inputs.news_coverage
    if coverage and coverage.get('scope') == 'FINITE_GLOBAL_FEED':
        fresh = is_fresh(datetime.fromisoformat(coverage['captured_at']), timedelta(hours=1), now=now)
        player_ids = {row.player_id for row in inputs.values} | dict(getattr(inputs, 'weekly_position_ranks', ())).keys()
        return {pid: fresh for pid in player_ids}
    return dict(inputs.news_fresh)


def _publication_check(inputs, snapshot, *, client, clock):
    team = next(row for row in snapshot.teams if row.roster_id == snapshot.user_roster_id)
    relevant_ids = (
        {row.player_id for row in getattr(inputs, "values", ())}
        | {row.player_id for row in getattr(inputs, "projections", ())}
        | set(team.player_ids)
        | set(getattr(inputs, "availability_by_player", ()))
    )
    proof = revalidate_snapshot(
        snapshot, client=client, clock=clock, relevant_player_ids=relevant_ids,
    )
    if inputs.drop_legality_context is not None:
        matchups = (client or SleeperClient()).league_matchups(snapshot.league.league_id, snapshot.manifest.current_week)
        starters = next((sorted(str(pid) for pid in row['starters']) for row in matchups
                         if str(row.get('roster_id')) == snapshot.user_roster_id and 'starters' in row), None)
        if starters != inputs.drop_legality_context.get('starters'):
            raise StaleData('Matchup starters changed during analysis; refresh drop legality and rerun')
        proof['matchup_verified_at'] = clock().isoformat()
        proof['matchup_starters'] = starters
        proof['verified_at'] = proof['matchup_verified_at']
    final_time = datetime.fromisoformat(proof['verified_at'])
    validate_sources(inputs.source_evidence, now=final_time)
    if not is_fresh(inputs.captured_at, timedelta(minutes=10), now=final_time):
        raise StaleData('Waiver inputs expired during publication validation')
    # A start-time legality proof cannot authorize a new move after kickoff.
    for row in (inputs.drop_legality_evidence or {}).values():
        kickoff = row.get('kickoff_at')
        if row.get('legal') is True and kickoff:
            at = datetime.fromisoformat(kickoff)
            if inputs.captured_at < at <= final_time:
                raise StaleData('A game started during analysis; refresh drop legality and rerun')
    return proof


def _load_policy_for_league(
    league_key: str,
    policy_path: str | Path | None,
    config_path: str | Path | None = None,
):
    return load_waiver_policy(
        resolve_league_policy_path(
            league_key,
            "waiver_decision",
            config_path=config_path,
            explicit_path=policy_path,
        )
    )


def _player_cache_fresh(path: Path, now: datetime) -> bool:
    if not path.exists():
        return False
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        captured_at = datetime.fromisoformat(str(value["captured_at"]))
        return is_fresh(captured_at, timedelta(minutes=5), now=now)
    except (KeyError, TypeError, ValueError):
        return False


def waiver_refresh_plan(
    league_id: str,
    current_week: int,
    *,
    player_cache_hit: bool,
) -> CallPlan:
    return build_call_plan(
        [
            PlannedCall("nfl_state", "Sleeper", "/state/nfl"),
            PlannedCall("league", "Sleeper", f"/league/{league_id}"),
            PlannedCall("users", "Sleeper", f"/league/{league_id}/users"),
            PlannedCall("rosters", "Sleeper", f"/league/{league_id}/rosters"),
            PlannedCall(
                "players",
                "Sleeper",
                "/players/nfl",
                fresh_cache_hit=player_cache_hit,
            ),
            PlannedCall(
                "transactions",
                "Sleeper",
                f"/league/{league_id}/transactions/{current_week}",
            ),
        ],
        DailyRequestBudget(),
    )


def refresh_waiver_snapshot(
    league_key: str,
    *,
    config_path: str | Path | None = None,
    player_cache_path: str | Path = "data/cache/waiver/sleeper/players_nfl.json",
    output_path: str | Path | None = None,
    client: SleeperClient | None = None,
    availability_by_player: dict[str, str] | None = None,
) -> WaiverRefreshResult:
    league_config = find_league_config(league_key, config_path)
    owner = load_owner_config(config_path)
    league_id = str(league_config["league_id"])
    user_id = str(owner.get("sleeper_user_id") or "")
    if not user_id:
        raise ValueError("Configured Sleeper user ID is required")
    now = datetime.now(timezone.utc)
    cache_path = Path(player_cache_path)
    cache_hit = _player_cache_fresh(cache_path, now)
    bundle = SleeperAdapter(
        client or SleeperClient(), player_cache_path=cache_path
    ).fetch_waiver(league_id)
    snapshot = build_waiver_snapshot(
        league_key=league_key,
        user_id=user_id,
        sleeper=bundle,
        expected_user_roster_id=str(league_config["user_roster_id"]),
        availability_by_player=availability_by_player,
    )
    plan = waiver_refresh_plan(
        league_id,
        snapshot.manifest.current_week,
        player_cache_hit=cache_hit,
    )
    target = Path(
        output_path
        or Path("data/exports/waiver")
        / league_key
        / snapshot.manifest.analysis_id
        / "snapshot.json"
    )
    save_waiver_snapshot(snapshot, target)
    return WaiverRefreshResult(snapshot=snapshot, call_plan=plan, output_path=target)


def waiver_refresh_report(result: WaiverRefreshResult) -> dict[str, Any]:
    snapshot = result.snapshot
    acquisition_counts = Counter(item.state for item in snapshot.acquisitions)
    user_capacity = next(
        item for item in snapshot.roster_capacity if item.roster_id == snapshot.user_roster_id
    )
    return {
        "product": snapshot.product,
        "operation": "DATA-ONLY REFRESH",
        "league": snapshot.league_key,
        "season": snapshot.league.season,
        "current_week": snapshot.manifest.current_week,
        "current": snapshot.current,
        "roster_snapshot_complete": snapshot.completeness.roster_snapshot_complete,
        "snapshot_complete": snapshot.completeness.snapshot_complete,
        "acquisition_state_complete": snapshot.completeness.acquisition_state_complete,
        "teams": len(snapshot.teams),
        "owned_players": len(snapshot.owner_by_player),
        "supported_players": len(snapshot.players),
        "user_roster_id": snapshot.user_roster_id,
        "user_open_active_slots": user_capacity.open_active_slots,
        "user_reserve_legal": user_capacity.reserve_legal,
        "acquisition_state_counts": dict(sorted(acquisition_counts.items())),
        "manifest_id": snapshot.manifest.analysis_id,
        "call_plan": {
            "provider": "Sleeper",
            "http_methods": ["GET"],
            "total_inputs": len(result.call_plan.calls),
            "network_gets": len(result.call_plan.calls) - result.call_plan.cache_hits,
            "cache_hits": result.call_plan.cache_hits,
            "fantasypros_calls": result.call_plan.fantasypros_calls,
        },
        "capabilities": dict(snapshot.capabilities),
        "warnings": list(snapshot.warnings),
        "snapshot_path": str(result.output_path),
        "recommendation_generated": snapshot.recommendation_generated,
        "sleeper_write_performed": snapshot.sleeper_write_performed,
    }


def evaluate_entered_waiver(
    league_key: str,
    *,
    add: str,
    inputs_path: str | Path,
    drop: str | None = None,
    output_path: str | Path | None = None,
    player_cache_path: str | Path = "data/cache/waiver/sleeper/players_nfl.json",
    policy_path: str | Path | None = None,
    config_path: str | Path | None = None,
    client: SleeperClient | None = None,
    now: datetime | None = None,
    clock: Callable[[], datetime] | None = None,
) -> EnteredWaiverEvaluationResult:
    wall_clock = clock or (lambda: datetime.now(timezone.utc))
    input_check_time = now or wall_clock()
    input_path = Path(inputs_path)
    input_payload = json.loads(input_path.read_text(encoding='utf-8'))
    inputs = parse_waiver_evaluation_inputs(input_payload)
    if inputs.league_key != league_key:
        raise ValueError("Waiver evaluation inputs are for a different league")
    if not is_fresh(inputs.captured_at, timedelta(minutes=5), now=input_check_time):
        raise StaleData("Waiver value/legality inputs exceed the five-minute freshness gate")
    policy = _load_policy_for_league(league_key, policy_path, config_path)
    validate_sources(inputs.source_evidence, now=input_check_time)
    refresh = refresh_waiver_snapshot(
        league_key,
        config_path=config_path,
        player_cache_path=player_cache_path,
        client=client,
        availability_by_player=dict(inputs.availability_by_player),
    )
    priority_by_id = (
        build_waiver_priority_scores(
            players=refresh.snapshot.players,
            values=inputs.values,
            waiver_wire_evidence=inputs.waiver_wire_evidence,
            owner_by_player=dict(refresh.snapshot.owner_by_player),
            current_bye_teams=inputs.weeks[0].bye_teams,
            weights=WaiverPriorityWeights(
                weekly=policy.priority_weekly_weight,
                waiver=policy.priority_waiver_weight,
                ros=policy.priority_ros_weight,
            ),
        )
        if policy.priority_enabled
        else {}
    )
    evaluation = apply_waiver_policy(
        evaluate_waiver(
            refresh.snapshot,
            add=add,
            drop=drop,
            weeks=inputs.weeks,
            projections=inputs.projections,
            values=inputs.values,
            drop_legality=dict(inputs.drop_legality),
            news_fresh=_news_freshness(inputs, input_check_time),
            contingencies=inputs.contingencies,
            waiver_wire_evidence=inputs.waiver_wire_evidence,
            waiver_priorities=priority_by_id,
            ros_panel_evidence={**(inputs.ros_panel_evidence or {}), 'news_coverage': inputs.news_coverage},
            emergence_evidence=inputs.emergence_evidence,
            input_bundle_hash=inputs.input_hash,
            availability_source=inputs.availability_source,
            options=evaluation_options_for_policy(policy),
            now=now or refresh.snapshot.captured_at,
        ),
        policy,
    )
    final_check_time = wall_clock()
    if not is_fresh(inputs.captured_at, timedelta(minutes=5), now=final_check_time):
        raise StaleData("Waiver value/legality inputs expired during evaluation")
    proof = _publication_check(inputs, refresh.snapshot, client=client, clock=wall_clock)
    target = Path(
        output_path
        or refresh.output_path.with_name(
            f"waiver_evaluation_{evaluation.evidence_hash[:16]}.json"
        )
    )
    manifest = record_run(target, snapshot=refresh.snapshot,
        inputs={'bundle': input_payload,
                'request': {'operation': 'exact', 'add': add, 'drop': drop},
                'result_hash': evaluation.evidence_hash}, policy=policy,
        revalidation=proof, sources=inputs.source_evidence, as_of=evaluation.evaluated_at,
        readiness={'inputs_complete': waiver_evaluation_ready(evaluation),
                   'search_complete': None, 'candidate_confidence': {
                       'status': ('CONDITIONAL' if evaluation.decision and evaluation.decision.decision_path == 'CONDITIONAL_ROSTER_EVIDENCE'
                                  else 'UNQUANTIFIED'), 'decision_label': evaluation.decision_label,
                       'strongest_uncertainty': evaluation.strongest_uncertainty},
                   'informational_warnings': evaluation.warnings})
    save_waiver_evaluation(evaluation, target)
    return EnteredWaiverEvaluationResult(evaluation, refresh, target, input_path, manifest)


def waiver_evaluation_report(result: EnteredWaiverEvaluationResult) -> dict[str, Any]:
    value = json.loads(canonical_json(result.evaluation))
    value["output_path"] = str(result.output_path)
    value["input_path"] = str(result.input_path)
    value["refresh_call_plan"] = waiver_refresh_report(result.refresh)["call_plan"]
    value['run_manifest'] = manifest_summary(result.run_manifest)
    return value


def search_waivers(
    league_key: str,
    *,
    inputs_path: str | Path,
    output_path: str | Path | None = None,
    player_cache_path: str | Path = "data/cache/waiver/sleeper/players_nfl.json",
    policy_path: str | Path | None = None,
    config_path: str | Path | None = None,
    client: SleeperClient | None = None,
    now: datetime | None = None,
    enable_pruning: bool = True,
    exact_candidate_budget: int | None = None,
    clock: Callable[[], datetime] | None = None,
    objective: str = 'weekly',
    planning_policy_path: str | Path | None = None,
    availability_path: str | Path | None = None,
) -> WaiverSearchResult:
    wall_clock = clock or (lambda: datetime.now(timezone.utc))
    input_check_time = now or wall_clock()
    input_path = Path(inputs_path)
    input_payload = json.loads(input_path.read_text(encoding='utf-8'))
    inputs = parse_waiver_evaluation_inputs(input_payload)
    if inputs.league_key != league_key:
        raise ValueError("Waiver search inputs are for a different league")
    if not is_fresh(inputs.captured_at, timedelta(minutes=5), now=input_check_time):
        raise StaleData("Waiver search inputs exceed the five-minute freshness gate")
    policy = _load_policy_for_league(league_key, policy_path, config_path)
    validate_sources(inputs.source_evidence, now=input_check_time)
    refresh = refresh_waiver_snapshot(
        league_key,
        config_path=config_path,
        player_cache_path=player_cache_path,
        client=client,
        availability_by_player=dict(inputs.availability_by_player),
    )
    evaluation_time = now or wall_clock()
    if objective not in {'weekly', 'ros'}:
        raise ValueError('Waiver objective must be weekly or ros')
    planning_policy = load_plan_policy(planning_policy_path, league_key) if objective == 'weekly' else None
    availability = load_availability(availability_path, refresh.snapshot, now=evaluation_time)
    if availability and objective != 'weekly':
        raise ValueError('Availability scenarios require the weekly planning objective')
    performance: dict[str, Any] = {}
    search = search_waiver_candidates(
        refresh.snapshot,
        weeks=inputs.weeks,
        projections=inputs.projections,
        values=inputs.values,
        weekly_position_ranks=dict(inputs.weekly_position_ranks) if inputs.schema_version >= 11 else None,
        drop_legality=dict(inputs.drop_legality),
        news_fresh=_news_freshness(inputs, evaluation_time),
        contingencies=inputs.contingencies,
        waiver_wire_evidence=inputs.waiver_wire_evidence,
        ros_panel_evidence={**(inputs.ros_panel_evidence or {}), 'news_coverage': inputs.news_coverage},
        emergence_evidence=inputs.emergence_evidence,
        input_bundle_hash=inputs.input_hash,
        availability_source=inputs.availability_source,
        policy=policy,
        enable_pruning=enable_pruning,
        exact_candidate_budget=exact_candidate_budget,
        # Evaluate the immutable bundle and refreshed league snapshot at the
        # point when they passed the admission gate. Exhaustive search may run
        # for several minutes, so individual candidates must not acquire
        # different effective timestamps while the search is in progress.
        now=evaluation_time,
        metrics=performance,
        planning_policy=planning_policy,
        availability=availability,
    )
    final_check_time = wall_clock()
    if not is_fresh(inputs.captured_at, timedelta(minutes=10), now=final_check_time):
        raise StaleData("Waiver search inputs exceeded the ten-minute completion gate")
    proof = _publication_check(inputs, refresh.snapshot, client=client, clock=wall_clock)
    target = Path(
        output_path
        or refresh.output_path.with_name(
            f"waiver_search_{search.evidence_hash[:16]}.json"
        )
    )
    manifest = record_run(target, snapshot=refresh.snapshot,
        inputs={'bundle': input_payload,
                'request': {'operation': 'search', 'enable_pruning': enable_pruning,
                            'exact_candidate_budget': exact_candidate_budget,
                            'objective': objective, 'availability': availability,
                            'planning_policy': planning_policy},
                'result_hash': search.evidence_hash}, policy=policy,
        revalidation=proof, sources=inputs.source_evidence, as_of=evaluation_time,
        readiness=waiver_readiness(search))
    save_waiver_search(search, target)
    return WaiverSearchResult(search, refresh, target, input_path, manifest, performance)


def waiver_search_report(result: WaiverSearchResult) -> dict[str, Any]:
    value = json.loads(canonical_json(result.search))
    value["output_path"] = str(result.output_path)
    value["input_path"] = str(result.input_path)
    value["refresh_call_plan"] = waiver_refresh_report(result.refresh)["call_plan"]
    value['run_manifest'] = manifest_summary(result.run_manifest)
    if result.performance is not None:
        value['performance'] = {**result.performance, 'evidence_bytes': result.output_path.stat().st_size}
    return value


def waiver_search_action_summary(result: WaiverSearchResult) -> str:
    search = result.search
    if search.weekly_plan is not None:
        names = {p.player_id:p.name for p in result.refresh.snapshot.players}
        steps = search.weekly_plan.selected.steps
        unresolved = [c['position'] for c in search.weekly_plan.specialist_coverage
                      if c['status'] == 'UNRESOLVED']
        if unresolved:
            return 'REQUIRED STARTER COVERAGE UNRESOLVED: ' + ', '.join(unresolved)
        return '; '.join(('IR ' if s.kind == 'IR' else 'add ') + names.get(s.player_id,s.player_id)
            + (f'; drop {names.get(s.drop_player_id,s.drop_player_id)}' if s.drop_player_id else '')
            for s in steps) if steps else 'KEEP ROSTER'
    if search.recommended_action == "NO ACTION" or search.best_add_player_id is None:
        return "NO ACTION AMONG EVALUATED MOVES" if search.budget_excluded_player_ids else "NO ACTION"
    names = {
        player.player_id: player.name for player in result.refresh.snapshot.players
    }
    drop = (
        names.get(search.best_drop_player_id, search.best_drop_player_id)
        if search.best_drop_player_id
        else "open roster slot"
    )
    return (
        ("AMONG EVALUATED MOVES: " if search.budget_excluded_player_ids else "")
        + f"{search.best_decision_label}: add "
        f"{names.get(search.best_add_player_id, search.best_add_player_id)}; drop {drop}"
    )


def _plain_waiver_reason(reason: str) -> str:
    lower = reason.lower()
    if "selected-expert ownership value" in lower:
        return "Trusted experts still value the proposed drop more highly."
    if "market ownership value" in lower:
        return "The broader market still values the proposed drop more highly."
    if "current-week" in lower and "gain" in lower:
        return "The projected improvement this week is too small."
    if "material-news" in lower:
        return "The latest player-news evidence is not complete enough to act."
    return reason.rstrip(".") + "."


def _best_waiver_reason(evaluation: Any, selected: Any) -> str:
    decision = evaluation.decision
    if decision is None:
        return _plain_waiver_reason(evaluation.strongest_uncertainty)
    if evaluation.decision_label not in AFFIRMATIVE_LABELS:
        failed = [gate for gate in decision.gates if not gate.passed]
        if any(gate.name == 'same_position_ros_improvement' for gate in failed):
            return "The proposed drop ranks higher for the rest of the season."
        return (failed[0].explanation if failed else
                "Available evidence does not establish an acquisition.")
    path = decision.decision_path
    if path == "THREE_SIGNAL_WAIVER_VALUE":
        return "The acquisition improves available lineup value and clears the retention and roster checks."
    if path in {"K_RANK_PERFORMANCE", "DST_RANK_PERFORMANCE"}:
        return ("Weekly expert ranks and observed league-scored performance favor this one-for-one swap; "
                "projections do not establish a full custom-scoring point gain.")
    if path == "FRESH_RANK_DOMINANCE":
        return "The add ranks higher this week and for the rest of the season without losing projected value."
    if path == "DST_CURRENT_WEEK_STREAM":
        gain = selected.current_week_add_points - (selected.current_week_drop_points or 0.0)
        return f"Current-week league-scored DST forecast improves by {gain:+.2f} points"
    if path == "DST_ROLLING_STREAM":
        return "This defense clears both the current-week and four-week attainable-streamer baselines."
    if path == "DST_STREAM":
        return "This defense supplies the strongest approved current-week streaming gain."
    if path == "K_STREAM":
        return "This kicker supplies the strongest approved current-week streaming gain."
    if path == "IMMEDIATE":
        return "The move improves the usable lineup now and clears the value and safety checks."
    if path in {"INSURANCE", "QB_HOLD", "QB_INJURY_INSURANCE"}:
        return "The move adds useful roster insurance without giving up too much value."
    if path in {"CONTINGENT_UPSIDE", "EMERGING_UPSIDE"}:
        return "The upside case is strong enough to justify the roster change."
    return _plain_waiver_reason(evaluation.strongest_uncertainty)


def _special_team_lines(
    evaluations: Any, names: Mapping[str, str], position: str, limit: int = 3
) -> list[str]:
    ranked = sorted(
        (
            row
            for row in evaluations
            if row.add_position == position and row.candidates
            and row.candidates[0].same_position
        ),
        key=lambda row: (row.decision_label not in AFFIRMATIVE_LABELS, _evaluation_sort_key(row)),
    )
    ranked = [row for index, row in enumerate(ranked) if index < limit or row.decision_label in AFFIRMATIVE_LABELS]
    lines: list[str] = []
    for evaluation in ranked:
        selected = evaluation.candidates[0]
        drop_id = evaluation.selected_drop_player_id
        drop_name = names.get(drop_id, drop_id) if drop_id else "open slot"
        rank = selected.ownership.current_week_add_rank
        label = evaluation.decision_label or "PASS"
        rolling = (
            f" | 4W {selected.dst_streaming.weighted_advantage:+.2f}"
            if position == "DST" and selected.dst_streaming.applicable
            else ""
        )
        specialist = evaluation.decision.specialist_evidence if evaluation.decision else None
        basis = ""
        if evaluation.decision and evaluation.decision.decision_path == "CONDITIONAL_ROSTER_EVIDENCE":
            basis = " | CONDITIONAL: protected missing players may change this comparison"
        if specialist:
            basis += " | weekly ranks and scored results" if specialist.get("basis") == "RANK_PERFORMANCE" else " | weekly forecast"
        forecast = (f"{selected.current_week_add_points:.2f} pts | "
                    f"{selected.current_week_delta:+.2f} vs {drop_name}{rolling}"
                    if selected.current_week_projection_complete else
                    f"vs {drop_name} {position}{selected.ownership.current_week_drop_rank or '?'}")
        lines.append(
            f"- {names.get(evaluation.add_player_id, evaluation.add_player_id)}: "
            f"{position}{rank if rank is not None else '?'} | "
            f"{forecast} | {label}{basis}"
        )
    return lines


def _weekly_streamer_lines(search, names, snapshot):
    streamers = search.weekly_streamers
    if not streamers and search.schema_version < 14:
        streamers = weekly_skill_streamers(search.exact_evaluations, snapshot=snapshot)
    if not streamers:
        return []
    lines = ["WEEKLY SKILL STREAMERS - would enter this week's starting lineup",
             "Each option is an independent add/drop comparison. Combined claims require revalidation."]
    for row in streamers:
        drop = names.get(row.drop_player_id, row.drop_player_id) if row.drop_player_id else "open slot"
        cost = ""
        if row.drop_projected_points is not None:
            cost += f"; drop projects {row.drop_projected_points:.2f} points this week"
        if row.drop_rest_of_season_rank is not None:
            cost += f"; drop ROS position rank {row.drop_rest_of_season_rank}"
        rank = f"; weekly position rank {row.weekly_position_rank}" if row.weekly_position_rank is not None else ""
        displaced = ("; starts in place of " + ", ".join(names.get(pid, pid) for pid in row.displaced_starter_ids)
                     if row.displaced_starter_ids else "")
        estimate = " (estimate)" if row.projection_coverage.casefold() != "complete" else ""
        lines.append(f"- {names.get(row.add_player_id, row.add_player_id)} ({row.position}): "
                     f"{row.projected_points:.2f} pts{estimate}{rank}; lineup +{row.current_week_lineup_gain:.2f}{displaced}; "
                     f"evaluated with drop {drop}{cost}. {row.ros_tradeoff}.")
    return lines


def format_waiver_search(result: WaiverSearchResult) -> str:
    search = result.search
    names = {
        player.player_id: player.name for player in result.refresh.snapshot.players
    }
    if search.weekly_plan is not None:
        notes = _waiver_evidence_notes(search, names)
        lines = [format_weekly_plan(search.weekly_plan, names)]
        streamers = _weekly_streamer_lines(search, names, result.refresh.snapshot)
        if streamers:
            lines.extend(('', *streamers))
        if notes:
            lines.extend(('', 'EVIDENCE NOTES', *notes))
        lines.extend(('', 'BEFORE YOU ACT',
            'Confirm availability and claim mechanism in Sleeper. No bid or claim-success probability is predicted.'))
        return '\n'.join((*lines, *run_footer(getattr(result, 'run_manifest', None))))
    plan_lines = []
    for claim in search.claim_plan:
        add_name = names.get(claim.add_player_id, claim.add_player_id)
        drop_name = (
            names.get(claim.drop_player_id, claim.drop_player_id)
            if claim.drop_player_id
            else "open roster slot"
        )
        plan_lines.append(
            f"{claim.priority}. {claim.position} {add_name} -> drop {drop_name}"
        )
    best_evaluation = next(
        (
            row
            for row in search.exact_evaluations
            if row.add_player_id == search.best_add_player_id
            and row.selected_drop_player_id == search.best_drop_player_id
        ),
        None,
    )
    if best_evaluation is None:
        lines = [
            "BEST IDEA",
            "No safe add/drop move was proved.",
            "Why: " + _plain_waiver_reason(search.strongest_uncertainty),
        ]
    else:
        selected = best_evaluation.candidates[0]
        add_name = names.get(best_evaluation.add_player_id, best_evaluation.add_player_id)
        drop_id = best_evaluation.selected_drop_player_id
        drop_name = names.get(drop_id, drop_id) if drop_id else "open roster slot"
        heading = "BEST MOVE" if search.recommended_action != "NO ACTION" else "BEST IDEA — HOLD FOR NOW"
        lines = [
            heading,
            f"{best_evaluation.decision_label}: add {add_name} -> drop {drop_name}",
            "Why: " + _best_waiver_reason(best_evaluation, selected),
            (
                "Waiver Value: "
                f"{selected.waiver_value.add.composite_score:.1f} add"
                + (
                    f" vs {selected.waiver_value.drop.composite_score:.1f} drop"
                    if selected.waiver_value.drop is not None
                    and selected.waiver_value.drop.composite_score is not None
                    else " vs 0.0 open slot"
                )
                + (
                    f" ({selected.waiver_value.value_delta:+.1f})"
                    if selected.waiver_value.value_delta is not None
                    else " (not comparable)"
                )
                if selected.waiver_value.add is not None
                and selected.waiver_value.add.composite_score is not None
                else "Waiver Value: unavailable"
            ),
                f"This week: projected lineup change {selected.current_week_delta:+.2f} points."
                if selected.current_week_projection_complete or (
                    best_evaluation.add_position in {"QB", "RB", "WR", "TE"}
                    and waiver_evaluation_ready(best_evaluation))
                else "This week's comparison uses available expert rankings and scored performance.",
        ]

    if plan_lines:
        lines = ["CLAIM ORDER", *plan_lines,
                 "Claims using the same drop are backups for one roster spot.", "", *lines]
    if search.budget_excluded_player_ids:
        lines = [f"BUDGET LIMITED: {len(search.exact_evaluations)}/{len(search.eligible_candidate_ids)} adds evaluated; best overall move is unproved.",
                 "Not evaluated: " + ", ".join(names.get(pid, pid) for pid in search.budget_excluded_player_ids), *lines]
    streamers = _weekly_streamer_lines(search, names, result.refresh.snapshot)
    if streamers:
        lines.extend(("", *streamers))

    dst_lines = _special_team_lines(search.exact_evaluations, names, "DST")
    if dst_lines:
        lines.extend(("", "DEFENSE STREAMERS", *dst_lines))
    kicker_lines = _special_team_lines(search.exact_evaluations, names, "K")
    if kicker_lines:
        lines.extend(("", "KICKER STREAMERS", *kicker_lines))
    notes = _waiver_evidence_notes(search, names)
    if notes:
        lines.extend(("", "EVIDENCE NOTES", *notes))
    lines.extend(
        (
            "",
            "BEFORE YOU ACT",
            "Confirm free-agent versus waiver status in Sleeper. No bid or claim-success probability is predicted.",
        )
    )
    return "\n".join((*lines, *run_footer(getattr(result, 'run_manifest', None))))


def _waiver_evidence_notes(search, names):
    notes = []
    if search.weekly_plan_limitation:
        notes.append("Weekly roster plan is unavailable because " + search.weekly_plan_limitation + ".")
    weekly_gaps = [r for r in search.weekly_streamer_omissions
                   if r.reason != 'NO_CURRENT_WEEK_STARTER_IMPROVEMENT']
    if weekly_gaps:
        reasons = sorted({r.reason.split(':', 1)[0].lower().replace('_', ' ') for r in weekly_gaps})
        notes.append(f"Weekly streamer evidence or legal drops unavailable for {len(weekly_gaps)} players "
                     f"({', '.join(reasons)}). Details are saved in the audit.")
    selection = search.ros_panel_evidence or {}
    if selection.get("schema_version") == "roster-theory.waiver-expert-selection/v2":
        unmatched = selection.get("unmatched_weekly_player_ids") or ()
        if unmatched:
            notes.append(f"{len(unmatched)} weekly ranking entries could not be matched to Sleeper "
                         "and were excluded. Provider IDs are saved in the audit.")
        history = selection.get("history") or {}
        if not history.get("population_complete", False):
            notes.append("Historical expert coverage is partial; missing years receive a coverage penalty, "
                         "and selection does not establish the best panel across every expert.")
        maximum_rank = selection.get("maximum_weighted_average_rank")
        if maximum_rank is not None:
            notes.append(f"Experts need a recency-weighted average historical finish of "
                         f"{maximum_rank} or better to qualify.")
        for key, panel in sorted((selection.get("panels") or {}).items()):
            members = ", ".join(f"{row['expert_name']} ({row['weight']:.0%})"
                                for row in panel.get("members", ()))
            label = key.replace(':', ' ')
            target = panel.get("target_size")
            count = panel.get("selected_count")
            if target is not None:
                label += f" ({count}/{target} experts)"
            else:
                label += " experts"
            notes.append(f"{label}: {members or 'unavailable'}.")
            if target is not None and count is not None and count < target:
                available = panel.get("available_count", count)
                shortfall = " after applying source limits" if available > count else ""
                ballot_label = "ballot" if available == 1 else "ballots"
                notes.append(f"{key.replace(':', ' ')} selected {count} from {available} qualified "
                             f"published {ballot_label}{shortfall}.")
                if panel.get("status") == "UNAVAILABLE":
                    minimum = panel.get('minimum_size', selection.get('minimum_size', 2))
                    ballot_label = 'ballot is' if minimum == 1 else 'ballots are'
                    notes.append(f"{key.replace(':', ' ')} ranks are unavailable. "
                                 f"At least {minimum} {ballot_label} required.")
                elif key.startswith('ROS:') and count == 1:
                    notes.append(f"{key.replace(':', ' ')} uses one qualified publisher; "
                                 "agreement and dispersion across experts are unavailable.")
            updates = {row['expert_id']: row.get('position_update') for row in panel.get('candidates', ())}
            dates = ', '.join(f"{row['expert_name']} {updates.get(row['expert_id']) or 'update unavailable'}"
                              for row in panel.get('members', ()))
            if dates:
                notes.append(f"{key.replace(':', ' ')} updates: {dates}.")
    waiver = next((row.waiver_wire_evidence for row in search.exact_evaluations
                   if row.waiver_wire_evidence is not None), None)
    if waiver is not None:
        if not waiver.market_complete:
            notes.append("- Waiver rankings are stale or unavailable; scoring uses available weekly and ROS ranks.")
        if waiver.unmatched_fantasypros_ids or waiver.ambiguous_fantasypros_ids:
            count = len(waiver.unmatched_fantasypros_ids) + len(waiver.ambiguous_fantasypros_ids)
            notes.append(f"- {count} waiver-ranking entry/entries could not be matched reliably and are excluded.")
    for row in search.notable_candidates:
        if row.category in {'MISSING_EVIDENCE', 'NOT_EXACTLY_EVALUATED'}:
            notes.append(f"- {names.get(row.player_id, row.player_id)}: {row.reason}.")
    for row in search.omissions:
        if row.reason == 'ROSTER_PROJECTION_INCOMPLETE':
            name = names.get(row.player_id, row.player_id)
            notes.append(f"- {name}: complete custom-scoring forecast unavailable; "
                         "comparisons use independent available evidence where supported.")
        elif row.reason == 'ROSTER_VALUE_UNAVAILABLE':
            notes.append(f"- {names.get(row.player_id, row.player_id)}: ranking value unavailable; "
                         "moves depending on it are excluded.")
    incomplete = [row for row in search.omissions
                  if row.reason in {'INCOMPLETE_PROJECTION_COVERAGE', 'INCOMPLETE_VALUE_COVERAGE',
                                    'MATERIAL_NEWS_NOT_FRESH'}]
    if incomplete:
        shown = ', '.join(names.get(row.player_id, row.player_id) for row in incomplete[:5])
        suffix = f" and {len(incomplete) - 5} others" if len(incomplete) > 5 else ''
        notes.append(f"- Evidence unavailable for {shown}{suffix}; excluded comparisons are saved in the audit.")
    claims = {row.priority: row for row in search.claim_plan}
    for branch in search.claim_branch_checks:
        if not branch.accepted and branch.reason != 'Drop is no longer active on this branch':
            claim = claims.get(branch.priorities[-1]) if branch.priorities else None
            target = names.get(claim.add_player_id, claim.add_player_id) if claim else 'a claim'
            notes.append(f"- Combining {target} with earlier successful claims needs review: "
                         f"{_plain_waiver_reason(branch.reason)}")
    if any(row.decision and row.decision.decision_path == 'CONDITIONAL_ROSTER_EVIDENCE'
           for row in search.exact_evaluations):
        notes.append("- Some comparisons depend on missing roster evidence and remain suggestions only.")
    return list(dict.fromkeys(notes))


def format_waiver_evaluation(result: EnteredWaiverEvaluationResult) -> str:
    evaluation = result.evaluation
    names = {
        player.player_id: player.name for player in result.refresh.snapshot.players
    }
    selected = evaluation.candidates[0]
    emergence = next(
        (
            row
            for row in (
                evaluation.emergence_evidence.players
                if evaluation.emergence_evidence is not None
                else ()
            )
            if row.player_id == evaluation.add_player_id
        ),
        None,
    )
    drop_name = (
        names.get(evaluation.selected_drop_player_id, evaluation.selected_drop_player_id)
        if evaluation.selected_drop_player_id
        else "no drop (open slot)"
    )
    emerging_gate = (
        next(
            (
                gate
                for gate in evaluation.decision.gates
                if gate.name == "waiver_wire_support"
            ),
            None,
        )
        if evaluation.decision is not None
        else None
    )
    emerging_value = selected.emerging_upside
    current_week = (
        "unavailable (league-scored kicker forecast)"
        if evaluation.add_position == "K" and not selected.current_week_projection_complete
        else f"{selected.current_week_delta:+.2f}"
    )
    lines = [
        f"WAIVER ASSISTANT - {evaluation.league_key} - Weeks "
        f"{evaluation.horizon[0]}-{evaluation.horizon[-1]}",
        f"Decision: {evaluation.decision_label or 'NO LABEL'} "
        f"({evaluation.policy_version or 'no policy'})",
        f"Add: {names.get(evaluation.add_player_id, evaluation.add_player_id)} "
        f"({evaluation.acquisition_state}); drop: {drop_name}",
        f"Lineup {selected.lineup.weighted_delta:+.2f}; current week "
        f"{current_week}; depth {selected.lineup.depth_delta:+.2f}; "
        f"playoffs {selected.lineup.playoff_delta:+.2f}",
        f"Selected ownership {selected.ownership.selected_delta:+.2f}; market "
        f"{selected.ownership.market_delta:+.2f}; raw projection "
        f"{selected.ownership.raw_projection_delta:+.2f}",
        (
            "Waiver Value: "
            f"add {selected.waiver_value.add.composite_score:.1f}; "
            + (
                f"drop {selected.waiver_value.drop.composite_score:.1f}; "
                if selected.waiver_value.drop is not None
                and selected.waiver_value.drop.composite_score is not None
                else "drop 0.0 (open slot); "
            )
            + (
                f"difference {selected.waiver_value.value_delta:+.1f}"
                if selected.waiver_value.value_delta is not None
                else "difference unavailable"
            )
            if selected.waiver_value.add is not None
            and selected.waiver_value.add.composite_score is not None
            else "Waiver Value: unavailable"
        ),
        "FantasyPros Waiver Wire market overall rank (acquisition only): "
        + (
            str(selected.ownership.waiver_wire_market_add_rank)
            if selected.ownership.waiver_wire_market_add_rank is not None
            else "unavailable (not blended)"
        ),
        "FantasyPros Waiver Wire trusted-expert ranks (acquisition only): "
        + (
            ", ".join(
                f"{row.expert_id}=overall {row.overall_rank if row.overall_rank is not None else 'unavailable'}"
                f"/position {row.position_rank if row.position_rank is not None else 'unavailable'}"
                for row in selected.ownership.waiver_wire_selected_add_ranks
            )
            or "unavailable (not blended)"
        ),
        "Role/volume emergence evidence: "
        + (
            f"{emergence.classification}; normalized signal strength "
            f"{emerging_role_signal_strength(emergence):.3f}; affirmative eligible "
            f"{str(emergence.affirmative_eligible).lower()}"
            if emergence is not None
            else "unavailable"
        ),
        "Emerging Waiver Wire support: "
        + (
            f"{'passed' if emerging_gate.passed else 'failed'}; "
            f"{emerging_gate.explanation}"
            if emerging_gate is not None
            else "not the selected decision path; market and selected-expert ranks remain separate above"
        ),
        "Emerging-upside valuation: "
        + (
            f"breakout {emerging_value.breakout_gain:+.2f}; "
            f"useful role {emerging_value.useful_role_gain:+.2f}; "
            f"miss loss {emerging_value.miss_case_loss:+.2f}; "
            f"acquisition ceiling {emerging_value.acquisition_option_ceiling:.2f}; "
            f"retained-drop ceiling {emerging_value.retained_option_ceiling:.2f}; "
            f"incremental option {emerging_value.incremental_option_value:+.2f}; "
            "break-even "
            + (
                f"{emerging_value.break_even.hit_rate:.1%}"
                if emerging_value.break_even.hit_rate is not None
                else emerging_value.break_even.status
            )
            if emerging_value.status == "COMPLETE"
            else emerging_value.status
        ),
        f"Policy path: {evaluation.decision.decision_path if evaluation.decision else 'none'}; "
        f"gates passed: "
        f"{sum(gate.passed for gate in evaluation.decision.gates) if evaluation.decision else 0}/"
        f"{len(evaluation.decision.gates) if evaluation.decision else 0}",
        "Waiver context: priority "
        f"{evaluation.user_waiver_position if evaluation.user_waiver_position is not None else 'unavailable'}; "
        "budget used "
        f"{evaluation.user_waiver_budget_used if evaluation.user_waiver_budget_used is not None else 'unavailable'}"
        f"/{evaluation.user_waiver_budget_total if evaluation.user_waiver_budget_total is not None else 'unavailable'} "
        "(no bid or claim probability generated)",
        "Added player starts: "
        + (", ".join(f"W{week}" for week in selected.added_start_weeks) or "no projected weeks"),
        f"Drop candidates evaluated: {len(evaluation.candidates)}; exclusions: "
        f"{len(evaluation.exclusions)}",
        "Why: " + _best_waiver_reason(evaluation, selected),
        f"Saved evidence: {result.output_path}",
    ]
    replacement_weeks = tuple(
        row
        for row in selected.lineup.weeks
        if row.before_replacements or row.after_replacements
    )
    if selected.coverage_repair is not None:
        repair = selected.coverage_repair
        lines.insert(3, 'Required starter coverage: ' + repair.reason + (
            f'; actual owned-lineup gain {repair.owned_points_gain:+.2f} points this week'
            if repair.owned_points_gain is not None else
            '; weekly ranks and league-scored production used; complete point forecast unavailable'))
    if replacement_weeks:
        lines.insert(
            3,
            "Bye/inactive waiver floor (evaluated add excluded from its own baseline): "
            + "; ".join(
                f"W{row.week} before "
                + (
                    ", ".join(
                        names.get(player_id, player_id)
                        for player_id in row.before_replacements
                    )
                    or "none"
                )
                + ", after "
                + (
                    ", ".join(
                        names.get(player_id, player_id)
                        for player_id in row.after_replacements
                    )
                    or "none"
                )
                for row in replacement_weeks
            ),
        )
    if emerging_value.status == "COMPLETE":
        scenario_lines = []
        for comparison in emerging_value.scenario_comparisons:
            starts = ", ".join(
                f"W{week}" for week in comparison.act_now.starter_weeks
            ) or "none"
            scenario_lines.append(
                f"Emerging state {comparison.state}: ACT_NOW minus RETAIN_DROP "
                f"{comparison.act_now_minus_retain_drop:+.2f}; add starts {starts}; "
                f"replacement exposure {comparison.act_now.replacement_exposure:.2f}"
            )
        lines[11:11] = scenario_lines
        lines.insert(
            11 + len(scenario_lines),
            "Emerging break-even interpretation: "
            + emerging_value.break_even.explanation,
        )
    if evaluation.decision and evaluation.decision.reversal_conditions:
        lines.insert(
            -2,
            "Reversal conditions: "
            + " | ".join(evaluation.decision.reversal_conditions),
        )
    if 'real-world calibration' not in evaluation.strongest_uncertainty:
        lines.insert(-1, 'Evidence note: ' + evaluation.strongest_uncertainty)
    if evaluation.add_position in {"K", "DST"}:
        drop_id = evaluation.selected_drop_player_id
        drop_name = names.get(drop_id, drop_id) if drop_id else "open roster slot"
        lines.insert(
            6,
            "Special-team evidence: Week rank "
            + (
                str(selected.ownership.current_week_add_rank)
                if selected.ownership.current_week_add_rank is not None
                else "unavailable"
            )
            + "; season points "
            + (
                f"{selected.ownership.season_add_points:.2f} vs "
                f"{selected.ownership.season_drop_points:.2f}"
                if selected.ownership.season_add_points is not None
                and selected.ownership.season_drop_points is not None
                else "unavailable"
            )
            + "; ROS rank "
            + (
                str(selected.ownership.rest_of_season_add_rank)
                if selected.ownership.rest_of_season_add_rank is not None
                else "unavailable"
            )
            + "; rolling DST guard "
            + ("active" if evaluation.add_position == "DST" else "not applicable"),
        )
        if evaluation.add_position == "DST":
            drop_points = (
                f"{selected.current_week_drop_points:.2f} projected points"
                if selected.current_week_drop_points is not None
                else "no incumbent projection"
            )
            lines.insert(
                7,
                f"DST stream: {names.get(evaluation.add_player_id, evaluation.add_player_id)} "
                f"{selected.current_week_add_points:.2f} projected points "
                f"(DST{selected.ownership.current_week_add_rank or '?'}) vs "
                f"{drop_name} {drop_points} "
                f"(DST{selected.ownership.current_week_drop_rank or '?'}); "
                f"lineup gain {selected.current_week_delta:+.2f}",
            )
            if selected.dst_streaming.applicable:
                lines.insert(
                    8,
                    "DST rolling value: weighted target "
                    f"{selected.dst_streaming.weighted_target_points:.2f} vs attainable "
                    f"baseline {selected.dst_streaming.weighted_baseline_points:.2f}; "
                    f"advantage {selected.dst_streaming.weighted_advantage:+.2f}; "
                    "weeks "
                    + ", ".join(
                        f"W{row.week} {row.target_advantage:+.2f}×{row.weight:g}"
                        for row in selected.dst_streaming.weeks
                    ),
                )
    if selected.holding.applicable:
        lines.insert(
            6,
            "QB hold: streamer replacement "
            f"{selected.holding.streaming_replacement_value:.2f}; holding period "
            f"{selected.holding.holding_period} weeks; bench cost "
            f"{selected.holding.bench_slot_opportunity_cost:.2f}; net hold "
            f"{selected.holding.net_hold_value:+.2f}",
        )
        lines.insert(
            7,
            "QB hold roles: bye coverage "
            f"{selected.holding.required_bye_coverage_value:+.2f} "
            f"({', '.join(f'W{week}' for week in selected.holding.required_bye_weeks) or 'none'}); "
            f"discretionary {selected.holding.discretionary_start_value:+.2f}; "
            f"injury-insurance scenario {selected.holding.injury_insurance_value:+.2f}; "
            f"unused {len(selected.holding.unused_weeks)} weeks",
        )
    contingency = selected.contingency
    if (
        contingency.add.evidence_status != "NOT_PROVIDED"
        or contingency.drop is not None
        and contingency.drop.evidence_status != "NOT_PROVIDED"
    ):
        lines.insert(
            6,
            "Contingent option: retained "
            f"{contingency.retained_option_ceiling:.2f}; acquisition "
            f"{contingency.acquisition_option_ceiling:.2f}; incremental "
            f"{contingency.incremental_option_value:+.2f}; gate "
            f"{'passed' if contingency.incremental_gate_passed else 'failed'}; "
            f"add protected {str(contingency.add_protected).lower()}; drop protected "
            f"{str(contingency.drop_protected).lower()}",
        )
        for label, evidence in (
            ("add", contingency.add),
            ("drop", contingency.drop),
        ):
            if evidence is not None and evidence.evidence_status != "NOT_PROVIDED":
                lines.insert(
                    7,
                    f"Contingency {label}: {evidence.evidence_status}; role expansion "
                    f"{evidence.role_expansion_weighted_points:+.2f}; lineup ceiling "
                    f"{evidence.lineup_ceiling_gain:+.2f}; scenario depth "
                    f"{evidence.scenario_depth_above_waiver:.2f}; replacement exposure "
                    f"{evidence.replacement_exposure:.2f}",
                )
    return "\n".join((*lines, *run_footer(getattr(result, 'run_manifest', None))))
