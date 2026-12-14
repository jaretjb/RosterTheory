import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from roster_theory.core.errors import ProviderCapabilityMissing
from roster_theory.core.provenance import stable_hash
from roster_theory.stats_guy_fantasy import StatsGuyFantasyClient, StatsGuyFantasyError
from roster_theory.trade import finder
from roster_theory.trade.market import (
    _sign_board, additional_consolidation_ratio, normalize_stats_guy_players,
    resolve_trade_market_evidence, save_trade_market_board, trade_market_parameters,
)
from roster_theory.trade.target_optimizer import _fairness
from tests.test_trade_finder import inputs
from tests.test_trade_market import NOW, league, local_import, provider_payload
from tests.test_trade_staged_search import staged


class Offline:
    def players(self):
        raise StatsGuyFantasyError('offline')


class TradeMarketScoringTests(unittest.TestCase):
    def test_supported_tiers_come_from_actual_scoring_and_fixed_te_slots(self):
        self.assertEqual(trade_market_parameters(league()), {'tep':'std','passTd':'4pt'})
        tep = replace(league(), scoring=(('rec',0.5),('bonus_rec_te',0.5),('pass_td',6)))
        self.assertEqual(trade_market_parameters(tep), {'tep':'tep','passTd':'6pt'})
        self.assertEqual(trade_market_parameters(replace(tep, scoring=(('bonus_rec_te',1.5),))),
                         {'tep':'bigtep','passTd':'4pt'})
        self.assertEqual(trade_market_parameters(league('QB','TE','TE','FLEX'))['tep'], 'bigtep')

    def test_live_client_receives_tiers_and_response_echoes_are_required(self):
        requested=[]
        def transport(url):
            query=parse_qs(urlparse(url).query); requested.append(query)
            return {**provider_payload(), 'tep':query['tep'][0], 'passTd':query['passTd'][0]}
        rules=replace(league(), scoring=(('rec',0.5),('bonus_rec_te',0.5),('pass_td',6)))
        result=resolve_trade_market_evidence(league=rules,
            source=StatsGuyFantasyClient(transport=transport), now=NOW)
        self.assertEqual(requested,[{'tep':['tep'],'passTd':['6pt']}])
        self.assertEqual(result.board.te_premium_variant,'tep')
        self.assertFalse(result.board.league_scoring_exact)
        for field in ('tep','passTd'):
            wrong={**provider_payload(),field:'blend'}
            with self.assertRaises(ProviderCapabilityMissing):
                normalize_stats_guy_players(wrong,league=league(),now=NOW,captured_at=NOW)

    def test_cache_profiles_coexist_and_wrong_profile_is_not_a_fallback(self):
        class Source:
            def __init__(self, tier, passing, value):
                self.payload={**provider_payload(first_value=value), 'tep':tier,'passTd':passing}
            def players(self): return self.payload
        with tempfile.TemporaryDirectory() as tmp:
            archive=Path(tmp)
            resolve_trade_market_evidence(league=league(),source=Source('std','4pt',100),
                                         archive_dir=archive,now=NOW)
            other=replace(league(),scoring=(('bonus_rec_te',0.5),('pass_td',6)))
            resolve_trade_market_evidence(league=other,source=Source('tep','6pt',200),
                                         archive_dir=archive,now=NOW)
            self.assertEqual(len(list(archive.rglob('*.json'))),2)
            result=resolve_trade_market_evidence(league=league(),source=Offline(),
                                                archive_dir=archive,now=NOW)
            self.assertEqual(result.board.prices[0].value,100)
            missing=replace(league(),scoring=(('bonus_rec_te',2.0),))
            absent=resolve_trade_market_evidence(league=missing,source=Offline(),
                                                archive_dir=archive,now=NOW)
            self.assertEqual(absent.mode,'ECR-PROXY')

    def test_legacy_blend_and_other_provider_archives_do_not_leak_into_live_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive=Path(tmp)/'archive'
            board=normalize_stats_guy_players(provider_payload(),league=league(),now=NOW,captured_at=NOW)
            legacy=_sign_board(replace(board,te_premium_variant='TEP_MARKET_BLEND',
                stamp=replace(board.stamp,parameter_hash=stable_hash({'format':board.format}))))
            save_trade_market_board(legacy,archive/board.format/'legacy.json')
            imported=Path(tmp)/'import.json'; imported.write_text(json.dumps(local_import()))
            resolve_trade_market_evidence(league=league(),authorized_import_path=imported,
                                         archive_dir=archive,now=NOW)
            result=resolve_trade_market_evidence(league=league(),source=Offline(),
                                                archive_dir=archive,now=NOW)
            self.assertEqual(result.mode,'ECR-PROXY')

    def test_embedded_premium_is_not_added_or_sensitized_again(self):
        fair=_fairness(('a','b'),('c',),{'a':60,'b':40,'c':100},
            'STATS_GUY_FANTASY_API',0,0,(),consolidation=True,
            premium_policy_id='provisional',premium_ratio=0.25)
        self.assertEqual(fair.status,'FAIR')
        self.assertEqual(fair.user_price_delta,0)
        self.assertIsNone(fair.consolidation_premium_value)
        self.assertEqual(fair.premium_sensitivity,())

    def test_finder_construction_receives_zero_extra_premium(self):
        case=list(inputs());case[4]=replace(case[4],mode='STATS_GUY_FANTASY_API')
        with patch.object(finder,'_find',return_value='captured') as find:
            self.assertEqual(staged(tuple(case)),'captured')
        self.assertEqual(find.call_args.args[6].consolidation_premium_ratio,0)
        self.assertEqual(additional_consolidation_ratio(case[4],0.05),0)
        imported=replace(case[4],mode='AUTHORIZED_LOCAL_IMPORT',
                         board=replace(case[4].board,provider='Licensed Fixture'))
        self.assertEqual(additional_consolidation_ratio(imported,0.05),0.05)
