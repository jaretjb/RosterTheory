import unittest
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

from roster_theory.waiver.evaluation import evaluate_waiver
from roster_theory.waiver.policy import apply_waiver_policy
from roster_theory.waiver.weekly import WeeklyPlanPolicy, build_weekly_plan
from tests import test_waiver_policy as specialists
from tests.test_waiver_weekly_plans import fixture, NOW
from roster_theory.waiver.search import search_waiver_candidates, waiver_readiness
from roster_theory.waiver.weekly import format_weekly_plan
from roster_theory.waiver.service import waiver_search_action_summary


def coverage_fixture():
    s, weeks, projections, values, policy, legality, news, _ = fixture(ir=False, extra_qb=False)
    s = replace(s, players=tuple(replace(p, injury_status=None) if p.player_id == 'injured'
                                 else p for p in s.players))
    weeks = (replace(weeks[0], bye_teams=('QTEAM',)), *weeks[1:])
    values = tuple(replace(v, market_value=30, selected_rest_of_season_position_rank=30)
                   if v.player_id == 'weak' else v for v in values)
    return s, weeks, projections, values, policy, legality, news


class RequiredCoverageTests(unittest.TestCase):
    def evaluate(self, data, add='marginal', drop='weak'):
        s,w,p,v,policy,l,n = data
        return apply_waiver_policy(evaluate_waiver(s, add_player_id=add, drop_player_id=drop,
            weeks=w, projections=p, values=v, drop_legality=l, news_fresh=n, now=NOW),policy)

    def test_qb_bye_repair_uses_owned_gain_despite_ros_tradeoff(self):
        e = self.evaluate(coverage_fixture())
        self.assertEqual(e.decision.decision_path, 'REQUIRED_STARTER_COVERAGE')
        self.assertIn(e.decision_label, {'ADD NOW','CLAIM','ACQUIRE'})
        self.assertAlmostEqual(e.candidates[0].coverage_repair.owned_points_gain,20.12)
        self.assertLess(e.candidates[0].ownership.market_delta,0)

    def test_repair_cannot_drop_a_starter_or_elite_bye_hold(self):
        data = coverage_fixture()
        for drop in ('r','q','te'):
            with self.subTest(drop=drop):
                e = self.evaluate(data, drop=drop)
                self.assertNotEqual(e.decision.decision_path, 'REQUIRED_STARTER_COVERAGE')

    def test_missing_news_and_optional_depth_do_not_receive_exception(self):
        data = list(coverage_fixture())
        data[6] = {}
        self.assertNotEqual(self.evaluate(tuple(data)).decision.decision_path,
                            'REQUIRED_STARTER_COVERAGE')
        data = list(coverage_fixture())
        data[1] = tuple(replace(w, bye_teams=()) for w in data[1])
        self.assertIsNone(self.evaluate(tuple(data)).candidates[0].coverage_repair)

    def test_kicker_bye_does_not_require_an_invented_incumbent_rank(self):
        helper = specialists.WaiverDecisionPolicyTests()
        for missing in (False,True):
            with self.subTest(missing_forecasts=missing):
                e = helper.special_team_evaluation('K', current_delta=2.0, incumbent_bye=True,
                    missing_forecasts=missing, ros_rank=15)
                self.assertEqual(e.decision.decision_path,'REQUIRED_STARTER_COVERAGE')
                self.assertIsNone(e.candidates[0].ownership.current_week_drop_rank)
                self.assertIsNone(e.candidates[0].coverage_repair.owned_points_gain)

    def test_defense_bye_uses_rank_and_results_with_complete_or_missing_forecasts(self):
        helper = specialists.WaiverDecisionPolicyTests()
        for missing in (False, True):
            with self.subTest(missing_forecasts=missing):
                result = helper.special_team_evaluation('DST', current_delta=2,
                    incumbent_bye=True, missing_forecasts=missing, ros_rank=5)
                self.assertEqual(result.decision.decision_path, 'REQUIRED_STARTER_COVERAGE')
                self.assertEqual(result.decision.specialist_evidence['method'], 'REQUIRED_DEFENSE_COVERAGE')
                self.assertIn(result.decision_label, {'ADD NOW', 'CLAIM', 'ACQUIRE'})
                self.assertIsNone(result.candidates[0].coverage_repair.owned_points_gain)

    def test_defense_coverage_rejects_stale_production_and_protects_elite_bye_hold(self):
        helper = specialists.WaiverDecisionPolicyTests()
        policy = specialists.load_waiver_policy(specialists.POLICY_PATH)
        for missing in (False, True):
            result = helper.special_team_evaluation('DST', current_delta=2,
                incumbent_bye=True, missing_forecasts=missing, ros_rank=5)
            candidate = result.candidates[0]
            for ownership in (
                replace(candidate.ownership, performance_add_as_of=NOW-timedelta(days=4)),
                replace(candidate.ownership, rest_of_season_drop_rank=2),
            ):
                with self.subTest(missing=missing, ownership=ownership):
                    changed = apply_waiver_policy(replace(result,
                        candidates=(replace(candidate, ownership=ownership),)), policy)
                    self.assertNotEqual(changed.decision.decision_path, 'REQUIRED_STARTER_COVERAGE')
                    if missing or ownership.rest_of_season_drop_rank == 2:
                        self.assertNotIn(changed.decision_label, {'ADD NOW', 'CLAIM', 'ACQUIRE'})

    def defense_search(self, *, elite=False, open_slot=False, no_news=False, no_targets=False,
                       partial_skill_values=False):
        from tests.test_waiver_joint_plans import fixed_specialist_gap_fixture
        from tests.test_waiver_evaluation import weeks, legality
        from roster_theory.waiver.snapshot import _capacity
        from pathlib import Path
        s, projections, values = fixed_specialist_gap_fixture()
        # Production bundles can carry the audited bye on the projection row
        # while the week record has no separate bye-team list.
        current_weeks = weeks()
        projections = tuple(replace(row, league_points=0, coverage_status='verified_bye_zero')
            if row.player_id == 'dst' and row.week == 1 else
            replace(row, coverage_status='scoring_incomplete_v1:missing_statistic=fum_rec')
            if row.player_id == 'fa_dst' else row for row in projections)
        values = tuple(replace(row, season_points=30, season_sample_size=5,
            performance_as_of=NOW, rest_of_season_position_rank=2 if elite and row.player_id == 'dst' else 10,
            current_week_position_rank=None if row.player_id == 'dst' else 3)
            if row.player_id in {'dst', 'fa_dst'} else row for row in values)
        if partial_skill_values:
            values = tuple(replace(row, coverage_status='unavailable')
                if row.player_id not in {'k', 'dst', 'fa_k', 'fa_dst'} else row for row in values)
        if open_slot:
            rules = replace(s.league, roster_positions=(*s.league.roster_positions, 'BN'))
            s = replace(s, league=rules,
                roster_capacity=tuple(_capacity(rules, team, s.players) for team in s.teams))
        if no_targets:
            s = replace(s, acquisitions=tuple(replace(a, state='LOCKED')
                if a.player_id == 'fa_dst' else a for a in s.acquisitions))
        policy = specialists.load_waiver_policy(Path(specialists.POLICY_PATH))
        result = search_waiver_candidates(s, weeks=current_weeks, projections=projections, values=values,
            policy=policy, drop_legality={**legality(), 'k': True, 'dst': True},
            news_fresh={pid: not (no_news and pid == 'fa_dst') for pid in
                ('add', 'fa_rb', 'fa_wr', 'fa_te', 'fa_k', 'fa_dst')},
            availability_source='synthetic', input_bundle_hash='required-defense-test', now=NOW,
            planning_policy=WeeklyPlanPolicy(s.league_key))
        return s, result

    def test_search_fills_defense_bye_and_records_unresolved_failed_claim(self):
        s, search = self.defense_search()
        plan = search.weekly_plan
        self.assertTrue(any(step.player_id == 'fa_dst' for step in plan.selected.steps))
        coverage = next(c for c in plan.specialist_coverage if c['position'] == 'DST')
        self.assertEqual((coverage['available_before'], coverage['available_after']), (0, 1))
        failed = next(b for b in plan.failed_claim_branches if b['failed_player_id'] == 'fa_dst')
        self.assertTrue(any(c['status'] == 'UNRESOLVED' for c in failed['specialist_coverage']))

    def test_partial_skill_values_do_not_hide_rank_only_defense_candidates(self):
        for elite in (False, True):
            with self.subTest(elite=elite):
                _, search = self.defense_search(elite=elite, partial_skill_values=True)
                self.assertIn('fa_dst', search.eligible_candidate_ids)
                coverage = next(c for c in search.weekly_plan.specialist_coverage if c['position'] == 'DST')
                if elite:
                    self.assertEqual(coverage['candidate_player_ids'], ('fa_dst',))
                else:
                    self.assertEqual(coverage['available_after'], 1)

    def test_search_uses_open_spot_to_retain_elite_defense(self):
        _, search = self.defense_search(elite=True, open_slot=True)
        step = next(s for s in search.weekly_plan.selected.steps if s.player_id == 'fa_dst')
        self.assertIsNone(step.drop_player_id)
        self.assertTrue(waiver_readiness(search)['inputs_complete'])

    def test_unresolved_defense_vacancy_is_visible_and_incomplete(self):
        for options in ({'elite': True}, {'no_news': True}, {'no_targets': True}):
            with self.subTest(options=options):
                s, search = self.defense_search(**options)
                plan = search.weekly_plan
                coverage = next(c for c in plan.specialist_coverage if c['position'] == 'DST')
                self.assertEqual(coverage['status'], 'UNRESOLVED')
                self.assertFalse(waiver_readiness(search)['inputs_complete'])
                report = format_weekly_plan(plan, {p.player_id: p.name for p in s.players})
                self.assertIn('Required defense pickup', report)
                self.assertNotIn('Keep the roster;', report)
                summary = waiver_search_action_summary(SimpleNamespace(
                    search=search, refresh=SimpleNamespace(snapshot=s)))
                self.assertEqual(summary, 'REQUIRED STARTER COVERAGE UNRESOLVED: DST')
                if options.get('elite'):
                    self.assertIn('Free Defense', report)

    def test_conditional_failed_target_is_removed_from_exact_pool(self):
        s,w,p,v,policy,l,n = coverage_fixture()
        # Include another usable QB so the failed preferred claim has a repair.
        def exact(branch, add, drop):
            result = self.evaluate((branch,w,p,v,policy,l,n),add,drop)
            failed = {a.player_id for a in branch.acquisitions
                      if a.state == 'LOCKED' and a.owner_roster_id is None}
            for candidate in result.candidates:
                self.assertFalse(failed.intersection(candidate.holding.streaming_candidate_ids))
                for row in candidate.lineup.weeks:
                    self.assertFalse(failed.intersection(row.before_replacements))
            return result
        evaluations = tuple(self.evaluate((s,w,p,v,policy,l,n),pid)
                            for pid in ('marginal','backup'))
        result = build_weekly_plan(s,weeks=w,projections=p,values=v,evaluations=evaluations,
            policy=policy,planning_policy=WeeklyPlanPolicy(s.league_key),drop_legality=l,
            news_fresh=n,input_hash='synthetic-coverage',exact_pair=exact)
        self.assertTrue(any(x.player_id=='marginal' for x in result.selected.steps))
        branch = result.failed_claim_branches[0]
        self.assertEqual(branch['failed_player_id'],'marginal')
        self.assertTrue(any(x.player_id=='backup' for x in branch['replacement_plan'].steps))
        self.assertFalse(any(x.player_id=='marginal' for x in branch['replacement_plan'].steps))

    def test_stale_kicker_production_does_not_receive_coverage_approval(self):
        helper = specialists.WaiverDecisionPolicyTests()
        e = helper.special_team_evaluation('K', current_delta=2, incumbent_bye=True,
                                         missing_forecasts=True, ros_rank=15)
        c = e.candidates[0]
        c = replace(c, ownership=replace(c.ownership, performance_add_as_of=NOW-timedelta(days=4)))
        from roster_theory.waiver.policy import load_waiver_policy
        p = load_waiver_policy(specialists.POLICY_PATH)
        result = apply_waiver_policy(replace(e,candidates=(c,)),p)
        self.assertNotEqual(result.decision.decision_path,'REQUIRED_STARTER_COVERAGE')
