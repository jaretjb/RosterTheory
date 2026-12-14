import csv
import json
import tempfile
import unittest
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from roster_theory.application.value_preparation import ValueInputs
from roster_theory.core.call_plan import build_call_plan
from roster_theory.core.errors import CoverageIncomplete
from roster_theory.core.models import RankObservation
from roster_theory.providers.cache import DailyRequestBudget
from roster_theory.providers.expert_accuracy import (
    AnnualExpertAccuracy, annual_accuracy_from_directory, load_weekly_accuracy_history,
    write_weekly_accuracy_history,
)
from roster_theory.providers.fantasypros import normalize_rankings
from roster_theory.providers.inseason_experts import CurrentExpert
from roster_theory.waiver.expert_selection import (
    WaiverExpertPreparation, historical_scores, select_position_panel, strict_selected_ranks,
    publication_issue,
)


NOW = datetime(2099, 10, 13, 12, tzinfo=timezone.utc)
YEARS = tuple(range(2094, 2099))
POSITIONS = ("QB", "RB", "WR", "TE")


def expert(i, source=None, positions=POSITIONS):
    return CurrentExpert(str(i), f"Expert {i}", source or f"Source {i}",
        tuple((p, NOW.isoformat()) for p in positions), (("ALL", 1),), (("ALL", 1),))


def annual(i, year, rank, field=100):
    return AnnualExpertAccuracy(year, str(i), f"Expert {i}", f"Source {i}", rank, field,
                               f"https://www.fantasypros.com/nfl/accuracy/?year={year}")


def ballot(player, i, rank, horizon="ROS", position="TE"):
    return RankObservation(player, horizon, "expert_ballot", str(i), position, rank, None)


def market(player, rank, horizon="ROS", position="TE"):
    return RankObservation(player, horizon, "market", None, position, rank, None)


def ranking(position, horizon, experts=("1",)):
    return {"year": 2099, "scoring": "HALF", "week": 6,
        "ranking_type_name": horizon, "last_updated": NOW.isoformat(),
        "expert_names": {i: f"Expert {i}" for i in experts},
        "players": [{"player_id": f"{position}-{j}", "player_name": f"Player {j}",
            "player_position_id": position, "player_team_id": "SEA", "pos_rank": f"{position}{j}",
            "rank_ecr": j, "experts": {i: j for i in experts}} for j in range(1, 4)]}


class FakeProvider:
    def __init__(self, *, unavailable=(), wrong_filter=False, ros_omits=(), unavailable_positions=()):
        self.calls = []
        self.unavailable, self.wrong_filter = unavailable, wrong_filter
        self.ros_omits = ros_omits
        self.unavailable_positions = unavailable_positions

    def get(self, endpoint, params):
        self.calls.append((endpoint, params))
        if endpoint.endswith("/experts"):
            return {"season": 2099, "experts": [{"expert_id": i, "name": f"Expert {i}",
                "source": f"Source {i}", "positions": {p: NOW.isoformat() for p in POSITIONS}}
                for i in range(1, 6) if not (params.get("ranking_type") == "ros" and str(i) in self.ros_omits)]}
        i = params["filters"].split(":")[0]
        raw = ranking(params["position"], "ROS" if "type" in params else "WEEKLY", (i,))
        if i in self.unavailable or params['position'] in self.unavailable_positions:
            raw["fallback_for"] = "ROS"
        if self.wrong_filter:
            raw["expert_names"]["999"] = "Unexpected expert"
        return raw


class HistoricalSelectionTests(unittest.TestCase):
    def test_consistent_five_year_expert_beats_one_recent_spike(self):
        rows = [annual(1, y, 10) for y in YEARS]
        rows += [annual(2, y, 80 if y != YEARS[-1] else 1) for y in YEARS]
        scores = historical_scores(rows, YEARS)
        self.assertGreater(scores["1"]["score"], scores["2"]["score"])
        expected = (0.08 * (1 - 9 / 99) + 0.15 * (1 - 9 / 99)
                    + 0.21 * (1 - 9 / 99) + 0.26 * (1 - 9 / 99) + 0.30 * (1 - 9 / 99))
        self.assertAlmostEqual(scores["1"]["score"], expected)

    def test_history_coverage_penalty_and_one_year_exclusion(self):
        rows = [annual(1, y, 10) for y in YEARS]
        rows += [annual(2, y, 10) for y in YEARS[-2:]] + [annual(3, YEARS[-1], 1)]
        scores = historical_scores(rows, YEARS)
        self.assertGreater(scores["1"]["score"], scores["2"]["score"])
        self.assertFalse(scores["3"]["eligible"])

    def test_quality_cutoff_is_independent_of_field_size_and_empty_seats(self):
        experts = tuple(expert(i) for i in range(1, 5))
        rows = [annual(1, y, 20, field=500) for y in YEARS]
        rows += [annual(2, y, 30, field=500) for y in YEARS]
        rows += [annual(3, y, 10) for y in YEARS[-2:]]
        rows += [annual(4, YEARS[-1], 1)]
        scores = historical_scores(rows, YEARS)
        members, evidence = select_position_panel(experts=experts, scores=scores,
            published_ids={"1", "2", "3", "4"}, position="RB", now=NOW, horizon="WEEKLY")
        self.assertEqual({m.expert_id for m in members}, {"1", "3"})
        self.assertEqual((evidence["selected_count"], evidence["available_count"], evidence["target_size"]),
                         (2, 2, 10))
        self.assertEqual(scores["1"]["weighted_average_rank"], 20)
        self.assertEqual(evidence["candidates"][1]["reason"], "historical_rank_above_quality_cutoff")
        self.assertEqual(evidence["candidates"][3]["reason"], "insufficient_historical_accuracy")

    def test_quality_cutoff_uses_recency_weights_over_observed_years(self):
        scores = historical_scores(
            [annual(1, YEARS[-2], 15), annual(1, YEARS[-1], 25),
             annual(2, YEARS[-2], 25), annual(2, YEARS[-1], 15)], YEARS)
        self.assertGreater(scores["1"]["weighted_average_rank"], 20)
        self.assertLess(scores["2"]["weighted_average_rank"], 20)
        self.assertFalse(scores["1"]["eligible"])
        self.assertTrue(scores["2"]["eligible"])

    def test_ten_seats_and_qualified_player_reserve(self):
        experts = tuple(expert(i) for i in range(1, 13))
        scores = historical_scores(
            [annual(i, y, i if i < 12 else 30) for i in range(1, 13) for y in YEARS], YEARS)
        members, evidence = select_position_panel(experts=experts, scores=scores,
            published_ids={e.expert_id for e in experts}, position="TE", now=NOW, horizon="ROS")
        self.assertEqual([m.expert_id for m in members], [str(i) for i in range(1, 11)])
        self.assertEqual(evidence["status"], "READY")
        selector = WaiverExpertPreparation("fixture")
        selector.evidence = {"panels": {"ROS:TE": evidence}}
        selector.panels[("ROS", "TE")] = members
        rows = selector.aggregate_ros(
            (market("a", 1), market("b", 2), market("c", 3)),
            (*[ballot("a", i, 1) for i in range(2, 13)],
             ballot("b", 1, 2), ballot("b", 12, 2),
             ballot("c", 1, 3), ballot("c", 11, 3), ballot("c", 12, 3)),
            {}, horizon="ROS")
        ranks = {r.player_id: r for r in rows}
        self.assertEqual(set(ranks), {"a", "b", "c"})
        self.assertEqual({e for e, _, _ in ranks['b'].contributions}, {'1'})
        self.assertEqual({e for e, _, _ in ranks["a"].contributions}, {str(i) for i in range(2, 12)})
        self.assertEqual({e for e, _, _ in ranks["c"].contributions}, {"1", "11"})
        self.assertAlmostEqual(sum(w for _, _, w in ranks["c"].contributions), 1)

    def test_position_and_horizon_coverage_are_independent_and_audited(self):
        experts = (expert(1, positions=("TE",)), expert(2), expert(3), expert(4))
        scores = historical_scores([annual(i, y, i) for i in range(1, 5) for y in YEARS], YEARS)
        te, _ = select_position_panel(experts=experts, scores=scores, published_ids={"1", "2", "3", "4"},
                                     position="TE", now=NOW, horizon="ROS")
        qb, evidence = select_position_panel(experts=experts, scores=scores,
            published_ids={"2", "3", "4"}, position="QB", now=NOW, horizon="ROS", advertised_ids={"1"})
        self.assertEqual([m.expert_id for m in te], ["1", "2", "3", "4"])
        self.assertEqual([m.expert_id for m in qb], ["2", "3", "4"])
        self.assertEqual(evidence["candidates"][0]["reason"], "missing_position_update")
        self.assertNotAlmostEqual(te[0].weight, te[1].weight)

    def test_source_cap_replaces_same_source_third_expert(self):
        experts = (expert(1, "Same"), expert(2, "Same"), expert(3, "Same"), expert(4))
        scores = historical_scores([annual(i, y, i) for i in range(1, 5) for y in YEARS], YEARS)
        members, audit = select_position_panel(experts=experts, scores=scores,
            published_ids={"1", "2", "3", "4"}, position="TE", now=NOW, horizon="ROS")
        self.assertEqual([m.expert_id for m in members], ["1", "2", "4"])
        self.assertEqual(next(r for r in audit["candidates"] if r["expert_id"] == "3")["reason"],
                         "source_concentration_limit")

    def test_stale_future_unknown_and_missing_history_are_distinct(self):
        old = replace(expert(1), position_updates=(("TE", (NOW - timedelta(days=15)).isoformat()),))
        future = replace(expert(2), position_updates=(("TE", (NOW + timedelta(days=1)).isoformat()),))
        scores = historical_scores([annual(i, y, i) for i in (1, 2) for y in YEARS], YEARS)
        _, audit = select_position_panel(experts=(old, future, expert(3)), scores=scores,
            published_ids={"1", "2", "3"}, position="TE", now=NOW, horizon="ROS", advertised_ids={"99"})
        reasons = {r["expert_id"]: r["reason"] for r in audit["candidates"]}
        self.assertEqual(reasons, {"1": "stale_position_update", "2": "future_position_update",
            "3": "insufficient_historical_accuracy", "99": "missing_current_expert_directory_identity"})

    def test_provider_month_day_update_retains_calendar_precision(self):
        current = replace(expert(1), position_updates=(("TE", "10/13"),))
        self.assertIsNone(publication_issue(current, "TE", NOW, timedelta(days=7)))
        future = replace(expert(1), position_updates=(("TE", "10/14"),))
        self.assertEqual(publication_issue(future, "TE", NOW, timedelta(days=7)), "future_position_update")

    def test_no_market_substitution_for_missing_or_partial_player_ballots(self):
        rows = strict_selected_ranks((market("a", 1), market("b", 2), market("missing", 3)),
            (ballot("a", 1, 2), ballot("a", 2, 1), ballot("b", 1, 1), ballot("b", 2, 2),
             ballot("missing", 1, 3)), {"TE": {"1": 0.7, "2": 0.3}}, horizon="ROS")
        by_id = {row.player_id: row for row in rows}
        self.assertEqual(set(by_id), {"a", "b"})
        self.assertEqual(by_id["b"].final_position_rank, 1)
        self.assertAlmostEqual(by_id["a"].raw_position_rank, 1.7)
        self.assertTrue(all(row.shrinkage_to_ecr == 0 for row in rows))

    def test_conflicting_duplicate_ballot_fails(self):
        with self.assertRaisesRegex(CoverageIncomplete, "Conflicting"):
            strict_selected_ranks((market("a", 1),), (ballot("a", 1, 1), ballot("a", 1, 2)),
                                  {"TE": {"1": 1}}, horizon="ROS")

    def test_missing_player_uses_next_available_experts_without_market_substitution(self):
        rows = strict_selected_ranks((market('injured', 99), market('healthy', 1)),
            (ballot('injured', 1, 40), ballot('injured', 3, 42), ballot('injured', 4, 44),
             ballot('healthy', 1, 1), ballot('healthy', 2, 2), ballot('healthy', 3, 3)),
            {'TE': {'1': .4, '2': .35, '3': .25}}, horizon='ROS',
            fallback_weights={'TE': {'1': .9, '2': .8, '3': .7, '4': .6}})
        injured = next(row for row in rows if row.player_id == 'injured')
        self.assertEqual({e for e, _, _ in injured.contributions}, {'1', '3', '4'})
        self.assertGreater(injured.raw_position_rank, 40)
        self.assertEqual(injured.market_position_rank, 99)
        self.assertEqual(injured.shrinkage_to_ecr, 0)
        self.assertEqual(len(rows), 2)

    def test_canonical_weekly_proxy_keeps_weighted_rank_and_separate_market(self):
        selector = WaiverExpertPreparation("fixture")
        from roster_theory.application.value_preparation import ExpertPoolMember
        selector.panels[("WEEKLY", "TE")] = (
            ExpertPoolMember("1", "Expert 1", "Source 1", 0.7),
            ExpertPoolMember("2", "Expert 2", "Source 2", 0.3))
        market_rows = (market("a", 1, "WEEKLY-PROXY"), market("b", 2, "WEEKLY-PROXY"))
        ballots = (ballot("a", 1, 2, "WEEKLY-PROXY"), ballot("a", 2, 1, "WEEKLY-PROXY"),
                   ballot("b", 1, 1, "WEEKLY-PROXY"), ballot("b", 2, 2, "WEEKLY-PROXY"))
        ranked = selector.aggregate_weekly(market_rows, ballots)
        self.assertEqual(next(r.position_rank for r in ranked if r.player_id == "b"), 1)
        self.assertEqual(market_rows[0].position_rank, 1)
        self.assertTrue(all(r.board_source == "historical_selected_experts" for r in ranked))


class PreparationTests(unittest.TestCase):
    def prepare(self, root, client, initial_ids=("1",)):
        path = root / "history.csv"
        write_weekly_accuracy_history(path,
            [annual(i, y, i if i < 5 else 30) for y in YEARS for i in range(1, 6)])
        datasets = {h: tuple(normalize_rankings(ranking(p, h, initial_ids), requested_horizon=h,
            board_source="market", captured_at=NOW) for p in POSITIONS) for h in ("WEEKLY", "ROS")}
        inputs = ValueInputs(datasets["WEEKLY"], datasets["ROS"], (), (), (),
                             build_call_plan([], DailyRequestBudget()))
        selector = WaiverExpertPreparation("fixture", history_path=path)
        with patch("roster_theory.waiver.expert_selection.pace_request"):
            prepared = selector.prepare_inputs(inputs,
                SimpleNamespace(league=SimpleNamespace(season=2099), manifest=SimpleNamespace(current_week=6)),
                client, root / "cache", root / "budget.json", NOW)
        return selector, prepared

    def test_missing_advertised_ballots_are_fetched_and_all_positions_audited(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            provider = FakeProvider()
            selector, prepared = self.prepare(root, provider)
            self.assertEqual(len(selector.evidence["panels"]), 8)
            self.assertTrue(selector.evidence["ros_accuracy_is_proxy"])
            self.assertTrue(all(len(p["members"]) == 4 for p in selector.evidence["panels"].values()))
            self.assertFalse(any(params.get("filters") == "5" for _, params in provider.calls))
            self.assertEqual(prepared.call_plan.fantasypros_calls, len(provider.calls))
            self.assertGreater(len(provider.calls), 2)
            resolution = selector(prepared, NOW)
            self.assertAlmostEqual(sum(m.weight for m in resolution.members), 1.0)
            self.assertNotEqual(resolution.members[0].weight, resolution.members[1].weight)
            self.assertEqual(resolution.evidence["member_weight_scope"],
                             "union_identity_list; rank weights are recorded per panel")
            self.assertEqual({m.expert_id for m in resolution.members}, {"1", "2", "3", "4"})
            # The same immutable sources are reusable without any provider calls.
            cached = FakeProvider()
            _, second = self.prepare(root, cached)
            self.assertEqual(cached.calls, [])
            self.assertEqual(second.call_plan.fantasypros_calls, 0)

    def test_unpublished_expert_is_recorded_and_two_member_panel_is_degraded(self):
        with tempfile.TemporaryDirectory() as directory:
            selector, _ = self.prepare(Path(directory), FakeProvider(unavailable=("2", "4")))
            panel = selector.evidence["panels"]["ROS:TE"]
            self.assertEqual(panel["status"], "DEGRADED")
            self.assertEqual(panel["selected_count"], 2)
            self.assertEqual(next(r for r in panel["candidates"] if r["expert_id"] == "2")["reason"],
                             "wrong_or_partial_ballot_horizon")

    def test_ignored_single_expert_filter_cannot_be_used_as_individual_ballot(self):
        with tempfile.TemporaryDirectory() as directory:
            selector, prepared = self.prepare(Path(directory), FakeProvider(wrong_filter=True), initial_ids=())
            self.assertTrue(selector.evidence['limitations'])
            self.assertEqual(selector.evidence['panels']['ROS:TE']['status'], 'UNAVAILABLE')
            self.assertEqual(selector.aggregate_ros(prepared.ros_rankings[0].observations,
                prepared.ros_rankings[0].contributor_observations, {}, horizon='ROS'), ())

    def test_one_verified_qualified_ros_publisher_retains_ranks_and_degraded_status(self):
        with tempfile.TemporaryDirectory() as directory:
            selector, prepared = self.prepare(Path(directory), FakeProvider(unavailable=('2', '3', '4')))
            panel = selector.evidence['panels']['ROS:TE']
            self.assertEqual(panel['selected_count'], 1)
            self.assertEqual(panel['minimum_size'], 1)
            self.assertEqual(panel['status'], 'DEGRADED')
            dataset = next(d for d in prepared.ros_rankings if d.observations[0].position == 'TE')
            selected = selector.aggregate_ros(dataset.observations, dataset.contributor_observations,
                                              {}, horizon='ROS')
            self.assertEqual(len(selected), 3)
            self.assertTrue(all({e for e, _, _ in row.contributions} == {'1'} for row in selected))
            weekly = next(d for d in prepared.weekly_rankings if d.observations[0].position == 'TE')
            self.assertEqual(selector.aggregate_weekly(weekly.observations, weekly.contributor_observations), ())

    def test_one_unavailable_position_does_not_discard_other_panels(self):
        with tempfile.TemporaryDirectory() as directory:
            selector, prepared = self.prepare(Path(directory),
                FakeProvider(unavailable_positions=('TE',)))
            self.assertEqual(selector.evidence['panels']['ROS:TE']['status'], 'DEGRADED')
            self.assertEqual(selector.evidence['panels']['ROS:TE']['selected_count'], 1)
            self.assertEqual(selector.evidence['panels']['ROS:TE']['minimum_size'], 1)
            self.assertEqual(selector.evidence['panels']['ROS:QB']['selected_count'], 4)
            qb = next(d for d in prepared.ros_rankings if d.observations[0].position == 'QB')
            self.assertEqual(len(selector.aggregate_ros(qb.observations,
                qb.contributor_observations, {}, horizon='ROS')), 3)

    def test_missing_ros_directory_identity_is_reconciled_without_borrowing_weekly_votes(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = FakeProvider(ros_omits=("2",))
            selector, prepared = self.prepare(Path(directory), provider)
            self.assertIn("2", selector.evidence["ros_identity_reconciliation"]["additional_identity_ids"])
            self.assertFalse(selector.evidence["ros_identity_reconciliation"]["publication_inferred"])
            self.assertIn("2", [m["expert_id"] for m in selector.evidence["panels"]["ROS:TE"]["members"]])
            self.assertTrue(any(params.get("filters") == "2" and params.get("type") == "ROS"
                                for _, params in provider.calls))
            self.assertTrue(all(row.horizon == "ROS" for dataset in prepared.ros_rankings
                                for row in dataset.contributor_observations))


class HistoryAuthorityTests(unittest.TestCase):
    def test_refreshed_history_retains_shared_csv_compatibility(self):
        from roster_theory.trade.experts import load_inseason_accuracy
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.csv"
            write_weekly_accuracy_history(path, [annual(i, y, i, 4) for y in YEARS for i in range(1, 5)])
            records = load_inseason_accuracy(path)
            self.assertEqual(len(records), 20)
            self.assertAlmostEqual(records[0].overall_percentile, 1.0)

    def test_public_top_ten_population_is_not_promoted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "history.csv"
            write_weekly_accuracy_history(path, [annual(i, y, i, 10) for y in YEARS for i in range(1, 11)])
            (root / f"inseason_accuracy_{YEARS[0]}.json").write_text(
                json.dumps({"payload": "Accuracy scores rank over 150 fantasy analysts"}), encoding="utf-8")
            with self.assertRaisesRegex(CoverageIncomplete, "public top-ten"):
                load_weekly_accuracy_history(path, YEARS, evidence_dir=root)

    def test_declared_accuracy_year_must_match_requested_completed_year(self):
        with self.assertRaisesRegex(CoverageIncomplete, "cannot replace"):
            annual_accuracy_from_directory({"accuracy_weekly_season": 2099,
                "accuracy_weekly_last_season": 2097, "experts": []}, 2098, source_url="fixture")

    def test_current_directory_cannot_stand_in_for_incomplete_annual_population(self):
        with self.assertRaisesRegex(CoverageIncomplete, "omits annual rank slots"):
            annual_accuracy_from_directory({"accuracy_weekly_season": 2098, "experts": [
                {"expert_id": 2, "name": "Expert 2", "accuracy_weekly": {"ALL": 2}}]},
                2098, source_url="fixture")

    def test_complete_correctly_declared_directory_is_usable(self):
        rows = annual_accuracy_from_directory({"accuracy_weekly_season": 2098, "experts": [
            {"expert_id": i, "name": f"Expert {i}", "accuracy_weekly": {"ALL": i}}
            for i in range(1, 4)]}, 2098, source_url="fixture")
        self.assertEqual(len(rows), 3)
        self.assertEqual({r.field_size for r in rows}, {3})


if __name__ == "__main__":
    unittest.main()
