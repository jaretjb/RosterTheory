import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from roster_theory.core.expert_qualification import qualify_expert
from roster_theory.trade.expert_panel import select_trade_ros_panel
from roster_theory.trade.board_service import _trade_panel


NOW = datetime(2026, 9, 23, 12, tzinfo=timezone.utc)
YEARS = tuple(range(2021, 2026))


def select_panel(value):
    qualification = {
        row.expert_id: qualify_expert(
            zip(YEARS[-2:], (dict(row.prior_weekly_accuracy)["ALL"],
                             dict(row.latest_weekly_accuracy)["ALL"])),
            YEARS,
        )
        for row in value.current_experts
    }
    return select_trade_ros_panel(value, NOW, league_key="league_alpha", qualification=qualification)


def expert(expert_id, latest, prior):
    return SimpleNamespace(
        expert_id=str(expert_id),
        name=f"Expert {expert_id}",
        source_name=f"Source {expert_id}",
        position_updates=tuple(
            (position, "2026-09-23T10:00:00+00:00")
            for position in ("QB", "RB", "WR", "TE")
        ),
        latest_weekly_accuracy=(("ALL", latest),),
        prior_weekly_accuracy=(("ALL", prior),),
    )


def inputs(experts, *, contributor_ids=None, published_ids=None):
    resolved_ids = contributor_ids or tuple(row.expert_id for row in experts)
    published_ids = resolved_ids if published_ids is None else published_ids
    rankings = tuple(
        SimpleNamespace(
            contributor_ids=resolved_ids,
            observations=(SimpleNamespace(position=position),),
            horizon="ROS", complete_horizon=True,
            contributor_observations=tuple(
                SimpleNamespace(expert_id=expert_id, position=position,
                                horizon="ROS", position_rank=1, overall_rank=None)
                for expert_id in published_ids
            ),
        )
        for position in ("QB", "RB", "WR", "TE")
    )
    return SimpleNamespace(ros_rankings=rankings, current_experts=tuple(experts))


class TradeRosPanelTests(unittest.TestCase):
    def test_unpublished_preferred_expert_is_replaced_by_next_qualified(self):
        result = select_panel(
            inputs(tuple(expert(str(i), i, i) for i in range(1, 5)),
                   published_ids=("2", "3", "4")),
        )
        self.assertEqual(tuple(row.expert_id for row in result.members), ("2", "3", "4"))
        excluded = next(row for row in result.evidence["candidates"] if row["expert_id"] == "1")
        self.assertEqual(excluded["reason"], "missing_ros_position_contribution")

    def test_backfills_only_the_minimum_from_next_best_actual_contributors(self):
        result = select_panel(
            inputs(
                (
                    expert("1", 10, 20),
                    expert("2", 18, 20),
                    expert("3", 30, 40),
                    expert("4", 110, 120),
                    expert("5", 1, 1),
                ),
                contributor_ids=("1", "2", "3", "4"),
            ),
        )
        self.assertEqual(tuple(row.expert_id for row in result.members), ("1", "2", "3"))
        self.assertEqual(result.evidence["status"], "DEGRADED")
        self.assertEqual(result.evidence["fallback_expert_ids"], ["3"])
        self.assertTrue(result.evidence["minimum_met"])
        self.assertTrue(result.evidence["market_ecr_remains_independent"])
        self.assertNotIn("5", tuple(row.expert_id for row in result.members))
        poor = next(
            row for row in result.evidence["candidates"] if row["expert_id"] == "4"
        )
        self.assertEqual(poor["reason"], "fallback_not_needed")
        self.assertEqual(poor["historical_qualification_issue"], "historical_rank_above_quality_cutoff")

    def test_two_contributors_are_degraded_and_reweighted(self):
        result = select_panel(inputs((expert("1", 10, 20), expert("2", 15, 20))))
        self.assertEqual(len(result.members), 2)
        self.assertEqual(result.evidence["status"], "DEGRADED")
        self.assertAlmostEqual(sum(row.weight for row in result.members), 1.0)

    def test_true_publisher_shortage_keeps_best_available_with_disclosure(self):
        result = select_panel(inputs((expert("1", 10, 20),)))
        self.assertEqual(tuple(row.expert_id for row in result.members), ("1",))
        self.assertFalse(result.evidence["minimum_met"])
        self.assertEqual(result.evidence["minimum_size"], 3)
        self.assertEqual(result.evidence["status"], "DEGRADED")
        self.assertTrue(result.evidence["limitations"])

    def test_one_preferred_publisher_uses_three_real_ros_publishers(self):
        result = select_panel(inputs((expert("1", 1, 1), expert("2", 30, 30),
                                     expert("3", 40, 40), expert("4", 90, 90))))
        self.assertEqual(tuple(row.expert_id for row in result.members), ("1", "2", "3"))
        self.assertEqual(result.evidence["fallback_expert_ids"], ["2", "3"])
        self.assertAlmostEqual(sum(row.weight for row in result.members), 1)

    def test_three_fallbacks_work_without_any_preferred_publisher(self):
        result = select_panel(inputs((expert("1", 30, 30), expert("2", 40, 40),
                                     expert("3", 50, 50), expert("4", 60, 60))))
        self.assertEqual(tuple(row.expert_id for row in result.members), ("1", "2", "3"))
        self.assertTrue(all(not row['preferred'] for row in result.evidence['candidates']))

    def test_fallback_never_admits_stale_or_unpublished_ballots(self):
        stale = expert("2", 21, 21)
        stale.position_updates = tuple((p, "2026-09-01T00:00:00Z")
                                       for p in ("QB", "RB", "WR", "TE"))
        result = select_panel(inputs((expert("1", 1, 1), stale, expert("3", 30, 30),
                                      expert("4", 40, 40), expert("5", 22, 22)),
                                     published_ids=("1", "2", "3", "4")))
        self.assertEqual(tuple(row.expert_id for row in result.members), ("1", "3", "4"))

    def test_uses_up_to_ten_preferred_publishers(self):
        result = select_panel(inputs(tuple(expert(str(i), i, i) for i in range(1, 13))))
        self.assertEqual(len(result.members), 10)
        self.assertEqual(result.evidence["status"], "READY")
        self.assertEqual(result.evidence["fallback_expert_ids"], [])

    def test_configured_pool_cannot_reintroduce_historical_hard_stop(self):
        value = inputs((expert("1", 1, 1), expert("2", 30, 30), expert("3", 40, 40)))
        history = tuple(SimpleNamespace(expert_id=str(i), year=year, overall_rank=rank)
                        for i, rank in ((1, 1), (2, 30), (3, 40)) for year in YEARS)
        with patch("roster_theory.trade.board_service.load_weekly_accuracy_history",
                   return_value=(history, {})), patch(
                       "roster_theory.trade.board_service._shared.load_expert_pool",
                       return_value=(SimpleNamespace(expert_id="1"),)):
            result = _trade_panel(value, NOW, "league_alpha", 2026, pool_path="configured.csv")
        self.assertEqual(tuple(row.expert_id for row in result.members), ("1", "2", "3"))
        self.assertEqual(result.evidence["supplemented_expert_ids"], ["2", "3"])
        self.assertTrue(result.evidence["minimum_met"])


if __name__ == "__main__":
    unittest.main()
