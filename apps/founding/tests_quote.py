from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.test import SimpleTestCase, TestCase

from . import config
from .models import PioneerSettings, PricingTier, Status
from .quote import Tier, quote, tier_for
from .services import expire_stale_quotes, extend_quote, refresh_quote
from .testing import make_application

TIERS = [Tier(*row) for row in config.DEFAULT_TIERS]
LAGOS = ZoneInfo("Africa/Lagos")


class TierForTests(SimpleTestCase):
    """Every edge of the table: under ₦10M; ₦10M to ₦30M; ₦30M to ₦80M; ₦80M to ₦200M; over ₦200M."""

    def test_every_boundary(self):
        cases = (
            (0, 1), (1, 1), (9_999_999, 1),
            (10_000_000, 2), (10_000_001, 2), (29_999_999, 2), (30_000_000, 2),
            (30_000_001, 3), (79_999_999, 3), (80_000_000, 3),
            (80_000_001, 4), (199_999_999, 4), (200_000_000, 4),
            (200_000_001, 5), (10_000_000_000, 5),
        )
        for fees, number in cases:
            with self.subTest(fees=fees):
                self.assertEqual(tier_for(fees, TIERS).number, number)

    def test_prices_and_slot_fees(self):
        expected = {1: (30_000, 10_000), 2: (60_000, 20_000), 3: (120_000, 40_000),
                    4: (250_000, 75_000), 5: (500_000, 150_000)}
        for tier in TIERS:
            self.assertEqual((tier.term_price, tier.slot_fee), expected[tier.number])

    def test_order_of_rows_does_not_matter(self):
        self.assertEqual(tier_for(50_000_000, list(reversed(TIERS))).number, 3)

    def test_negative_fees_refused(self):
        with self.assertRaises(ValueError):
            tier_for(-1, TIERS)

    def test_table_must_start_at_zero(self):
        with self.assertRaises(ValueError):
            tier_for(5, TIERS[1:])
        with self.assertRaises(ValueError):
            tier_for(5, [])

    def test_quote_with_given_tiers(self):
        q = quote(200, 50_000, TIERS)
        self.assertEqual((q.fees_per_term, q.tier.number, q.price, q.slot_fee, q.first_term_balance),
                         (10_000_000, 2, 60_000, 20_000, 40_000))


class TierConfigTests(TestCase):
    def test_seeded_rows_match_the_table(self):
        rows = [(t.number, t.label, t.fees_from, t.term_price, t.slot_fee) for t in PricingTier.objects.all()]
        self.assertEqual(rows, list(config.DEFAULT_TIERS))

    def test_changing_a_price_in_the_admin_rows_changes_the_next_quote(self):
        PricingTier.objects.filter(number=2).update(term_price=65_000, slot_fee=25_000)
        q = quote(200, 50_000)
        self.assertEqual((q.price, q.slot_fee), (65_000, 25_000))

    def test_settings_defaults(self):
        s = PioneerSettings.load()
        self.assertEqual((s.total_places, s.quote_valid_days, s.price_hold_terms, s.increase_cap_percent),
                         (10, 7, 3, 15))
        self.assertEqual(s.price_lock_words, "3 terms")
        self.assertFalse(s.self_service_open)
        self.assertEqual(PioneerSettings.objects.count(), 1)
        PioneerSettings(total_places=12).save()  # always the one row
        self.assertEqual(PioneerSettings.objects.count(), 1)
        self.assertEqual(PioneerSettings.load().total_places, 12)


class QuoteExpiryTests(TestCase):
    when = datetime(2026, 12, 16, 12, 0, tzinfo=LAGOS)

    def test_valid_for_seven_days(self):
        app = make_application(when=self.when)
        self.assertEqual(app.quote_valid_until, self.when + timedelta(days=7))
        self.assertFalse(app.quote_has_expired(self.when + timedelta(days=7)))
        self.assertTrue(app.quote_has_expired(self.when + timedelta(days=7, seconds=1)))

    def test_validity_follows_settings(self):
        s = PioneerSettings.load()
        s.quote_valid_days = 3
        s.save()
        app = make_application(when=self.when)
        self.assertEqual(app.quote_valid_until, self.when + timedelta(days=3))

    def test_only_open_quotes_expire(self):
        paid = make_application(when=self.when, status=Status.SLOT_PAID)
        self.assertFalse(paid.quote_has_expired(self.when + timedelta(days=30)))

    def test_expire_stale_quotes(self):
        old = make_application(when=self.when - timedelta(days=10))
        fresh = make_application(when=self.when)
        self.assertEqual(expire_stale_quotes(now=self.when), 1)
        old.refresh_from_db()
        fresh.refresh_from_db()
        self.assertEqual((old.status, fresh.status), (Status.EXPIRED, Status.QUOTED))

    def test_refresh_gives_a_new_quote_at_todays_price(self):
        app = make_application(when=self.when - timedelta(days=10))
        PricingTier.objects.filter(number=2).update(term_price=70_000)
        self.assertTrue(refresh_quote(app, now=self.when))
        app.refresh_from_db()
        self.assertEqual((app.status, app.term_price), (Status.QUOTED, 70_000))
        self.assertEqual(app.quote_valid_until, self.when + timedelta(days=7))
        self.assertFalse(refresh_quote(app, now=self.when))  # not expired: nothing to do

    def test_extend_keeps_the_price(self):
        app = make_application(when=self.when - timedelta(days=10))
        PricingTier.objects.filter(number=2).update(term_price=70_000)
        extend_quote(app, now=self.when)
        self.assertEqual((app.term_price, app.quote_valid_until), (60_000, self.when + timedelta(days=7)))

    def test_apply_quote_stores_fees_per_term(self):
        app = make_application(students=350, fee=85_000)
        self.assertEqual(app.expected_fees_collected_per_term, 29_750_000)
        self.assertEqual((app.tier, app.term_price, app.slot_fee), (2, 60_000, 20_000))

    def test_full_means_waiting(self):
        s = PioneerSettings.load()
        s.total_places = 0
        s.save()
        app = make_application()
        self.assertEqual(app.status, Status.WAITING)
        self.assertEqual(app.term_price, 60_000)  # still priced, for when a place opens


class PriceLockTests(TestCase):
    """A quote keeps the price hold it was given, whatever the setting says later."""

    def test_a_new_quote_saves_todays_hold_in_terms(self):
        from .services import apply_quote
        from .testing import make_application

        app = make_application()
        apply_quote(app)
        self.assertEqual(app.price_lock, "3 terms")

    def test_an_old_quote_keeps_its_months_on_its_page(self):
        from django.urls import reverse  # noqa: F401
        from .services import apply_quote
        from .testing import make_application
        from .tokens import quote_path

        app = make_application()
        apply_quote(app)
        app.price_lock = "12 months"
        app.save()
        page = self.client.get(quote_path(app))
        self.assertContains(page, "Your price held for 12 months")
        self.assertNotContains(page, "3 terms")

    def test_price_valid_until_the_group_closes(self):
        from datetime import date
        from django.utils import timezone
        from .services import cohort_closed, price_valid_until

        s = PioneerSettings.load()
        s.cohort_closes_on = date(2027, 1, 30)
        s.save()
        until = timezone.localtime(price_valid_until())
        self.assertEqual(until.date(), date(2027, 1, 30))
        self.assertTrue(cohort_closed(now=timezone.make_aware(timezone.datetime(2027, 1, 31, 9))))
        self.assertFalse(cohort_closed(now=timezone.make_aware(timezone.datetime(2027, 1, 30, 22))))
