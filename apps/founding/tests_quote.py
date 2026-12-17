from django.test import SimpleTestCase

from . import config
from .quote import quote, tier_for_fees


class TierBoundaryTests(SimpleTestCase):
    def assertTier(self, fees, number, price, slot_fee):
        tier = tier_for_fees(fees)
        self.assertEqual((tier.number, tier.price, tier.slot_fee), (number, price, slot_fee), fees)

    def test_every_boundary(self):
        cases = [
            (0, 1, 30_000, 10_000),
            (9_999_999, 1, 30_000, 10_000),
            (10_000_000, 2, 60_000, 20_000),
            (30_000_000, 2, 60_000, 20_000),
            (30_000_001, 3, 120_000, 40_000),
            (80_000_000, 3, 120_000, 40_000),
            (80_000_001, 4, 250_000, 75_000),
            (200_000_000, 4, 250_000, 75_000),
            (200_000_001, 5, 500_000, 150_000),
            (5_000_000_000, 5, 500_000, 150_000),
        ]
        for fees, number, price, slot_fee in cases:
            with self.subTest(fees=fees):
                self.assertTier(fees, number, price, slot_fee)

    def test_negative_fees_are_refused(self):
        with self.assertRaises(ValueError):
            tier_for_fees(-1)

    def test_tiers_are_in_order_and_each_slot_fee_is_less_than_its_price(self):
        self.assertEqual([t.number for t in config.TIERS], [1, 2, 3, 4, 5])
        for tier in config.TIERS:
            self.assertLess(tier.slot_fee, tier.price)


class QuoteTests(SimpleTestCase):
    def test_students_times_average_fee(self):
        q = quote(200, 50_000)  # ₦10,000,000 exactly: tier 2
        self.assertEqual(q.fees_per_term, 10_000_000)
        self.assertEqual((q.tier.number, q.price, q.slot_fee), (2, 60_000, 20_000))

    def test_first_term_balance_is_price_less_slot_fee(self):
        q = quote(100, 50_000)  # ₦5M: tier 1
        self.assertEqual(q.first_term_balance, 20_000)

    def test_one_naira_under_the_first_boundary(self):
        self.assertEqual(quote(1, 9_999_999).tier.number, 1)

    def test_large_school(self):
        self.assertEqual(quote(2_000, 150_000).tier.number, 5)  # ₦300M

    def test_negative_inputs_are_refused(self):
        with self.assertRaises(ValueError):
            quote(-1, 10_000)
