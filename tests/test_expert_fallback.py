import unittest

from roster_theory.core.expert_qualification import (
    HistoricalQualification, best_available_experts,
)


class ExpertFallbackTests(unittest.TestCase):
    def test_preferred_history_then_best_fallback_without_padding_to_ten(self):
        rows = [('good', HistoricalQualification(19, None), 60),
                ('backup', HistoricalQualification(21, 'historical_rank_above_quality_cutoff'), 50),
                ('worse', HistoricalQualification(80, 'historical_rank_above_quality_cutoff'), 1),
                ('next', HistoricalQualification(30, 'historical_rank_above_quality_cutoff'), 40)]
        self.assertEqual(best_available_experts(rows), ('good', 'backup', 'next'))

    def test_missing_history_uses_published_accuracy_after_known_history(self):
        self.assertEqual(best_available_experts([
            ('known', HistoricalQualification(30, 'historical_rank_above_quality_cutoff'), 80),
            ('new', None, 40), ('unknown', None, None),
            ('invalid', HistoricalQualification(None, 'invalid_historical_accuracy'), 1),
        ]), ('known', 'new', 'unknown'))

    def test_true_shortage_is_not_filled_with_fabricated_publishers(self):
        self.assertEqual(best_available_experts([('only', None, 5)]), ('only',))
        self.assertEqual(best_available_experts([]), ())

    def test_minimum_three_cannot_be_silently_lowered(self):
        with self.assertRaises(ValueError):
            best_available_experts([], minimum_size=2)
