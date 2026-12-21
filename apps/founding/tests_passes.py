"""Go live with a pass: pick a week, a month, a term or three terms, pay, go live.

What must hold: the four prices follow the term price as the spec sets them;
picking one makes that the amount a bank alert must match; a matched payment
makes the school live until the pass ends; then the school locks again on its
next visit, keeps its founding place, and renews the same way.
"""

from __future__ import annotations

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.core.roles import Role
from apps.schools.models import School, SchoolStatus

from . import golive
from .matching import match_alert
from .models import AlertStatus, GoLive, GoLiveStatus, PassKind, PioneerSettings
from .passes import ends_at, passes_for, price_of, term_ends
from .places import places_left
from .tests_golive import alert, open_setup, setup_school

User = get_user_model()


class PassPriceTests(TestCase):
    def test_tier_one_at_45000(self):
        prices = [p.price for p in passes_for(45_000)]
        self.assertEqual(prices, [7_500, 18_000, 45_000, 120_000])

    def test_founding_price_is_40_percent_off(self):
        self.assertEqual(
            [price_of(kind, 45_000, 40) for kind in PassKind.values],
            [4_500, 10_800, 27_000, 72_000],
        )

    def test_rounded_to_the_nearest_100(self):
        self.assertEqual(
            [price_of(kind, 250_000) for kind in PassKind.values],
            [41_700, 100_000, 250_000, 666_700],
        )

    def test_no_price_no_passes(self):
        self.assertEqual(passes_for(None), [])


def lagos(y, m, d, h=12):
    import datetime as dt

    return dt.datetime(y, m, d, h, tzinfo=dt.timezone(dt.timedelta(hours=1)))


class TermCalendarTests(TestCase):
    """Lagos State 2026/2027: terms end 18 Dec, 16 Apr and 30 Jul."""

    def test_a_term_pass_runs_to_the_end_of_this_term(self):
        self.assertEqual(ends_at("term", lagos(2026, 10, 5)).date().isoformat(), "2026-12-18")
        self.assertEqual(ends_at("term", lagos(2027, 2, 1)).date().isoformat(), "2027-04-16")

    def test_bought_in_the_holiday_it_covers_the_next_term(self):
        self.assertEqual(ends_at("term", lagos(2026, 12, 21)).date().isoformat(), "2027-04-16")

    def test_on_the_last_day_it_is_still_this_term(self):
        self.assertEqual(ends_at("term", lagos(2026, 12, 18, 9)).date().isoformat(), "2026-12-18")

    def test_three_terms_run_to_the_end_of_the_third(self):
        self.assertEqual(ends_at("three_terms", lagos(2026, 10, 5)).date().isoformat(), "2027-07-30")
        self.assertEqual(ends_at("three_terms", lagos(2027, 2, 1)).date().isoformat(), "2027-12-18")

    def test_old_dates_roll_on_a_year(self):
        self.assertEqual(ends_at("term", lagos(2028, 5, 2)).date().isoformat(), "2028-07-30")

    def test_week_and_month_are_fixed(self):
        start = lagos(2026, 10, 5)
        self.assertEqual((ends_at("week", start) - start).days, 7)
        self.assertEqual((ends_at("month", start) - start).days, 30)


class PickAndPayTests(TestCase):
    def setUp(self):
        open_setup()
        self.school, self.owner, self.go_live = setup_school(students=100, fee=150_000)  # tier 2, ₦60,000
        golive.price(self.go_live)

    def pick(self, kind, user=None):
        self.client.force_login(user or self.owner)
        return self.client.post(reverse("founding:choose_pass"), {"pass": kind})

    def test_picking_sets_the_amount_to_transfer(self):
        response = self.pick("month")
        self.assertRedirects(response, reverse("founding:go_live") + "#pay", fetch_redirect_response=False)
        self.go_live.refresh_from_db()
        # Tier 2's month is ₦24,000; a Founding School pays 40% less.
        self.assertEqual(
            (self.go_live.pass_kind, self.go_live.full_price, self.go_live.amount_due), ("month", 24_000, 14_400),
        )

    def test_only_the_owner_picks(self):
        bursar = User.objects.create_user(
            "bursar-pass", password="pw-long-enough-123", role=Role.BURSAR, school=self.school,
        )
        self.assertEqual(self.pick("week", user=bursar).status_code, 404)

    def test_a_made_up_pass_is_refused(self):
        self.pick("forever")
        self.go_live.refresh_from_db()
        self.assertEqual(self.go_live.pass_kind, "")

    def test_matched_payment_makes_it_live_until_the_pass_ends(self):
        self.pick("week")
        self.assertEqual(match_alert(alert(6_000, "BRIGHT STAR ACADEMY")), AlertStatus.MATCHED)
        self.school.refresh_from_db()
        self.go_live.refresh_from_db()
        self.assertEqual((self.go_live.status, self.school.status), (GoLiveStatus.LIVE, SchoolStatus.ACTIVE))
        left = self.school.paid_until - timezone.now()
        self.assertTrue(timedelta(days=6, hours=23) < left <= timedelta(days=7))

    def test_the_slot_fee_no_longer_matches_once_a_pass_is_picked(self):
        self.pick("week")
        self.assertEqual(match_alert(alert(20_000, "BRIGHT STAR ACADEMY")), AlertStatus.UNMATCHED)
        self.assertEqual(match_alert(alert(10_000, "BRIGHT STAR ACADEMY")), AlertStatus.UNMATCHED)  # full price

    def test_the_pass_ends_locks_again_keeps_the_place_and_renews(self):
        self.pick("week")
        match_alert(alert(6_000, "BRIGHT STAR ACADEMY"))
        self.go_live.refresh_from_db()
        self.assertEqual(self.go_live.founding_until, term_ends(3))
        taken = places_left()
        School.all_objects.filter(pk=self.school.pk).update(paid_until=timezone.now() - timedelta(minutes=1))

        # The next visit finds the pass ended.
        self.client.force_login(self.owner)
        page = self.client.get(reverse("founding:go_live"))
        self.assertContains(page, "Pass ended")
        self.school.refresh_from_db()
        self.go_live.refresh_from_db()
        self.assertEqual((self.go_live.status, self.school.status), (GoLiveStatus.LAPSED, SchoolStatus.SETUP))
        self.assertEqual(places_left(), taken)

        # Renewing works even with no places left for new schools.
        PioneerSettings.objects.filter(pk=1).update(total_places=0)
        self.pick("term")  # still within its three founding terms: ₦36,000
        self.assertEqual(match_alert(alert(36_000, "BRIGHT STAR ACADEMY", when=timezone.now())), AlertStatus.MATCHED)
        self.school.refresh_from_db()
        self.go_live.refresh_from_db()
        self.assertEqual((self.go_live.status, self.school.status), (GoLiveStatus.LIVE, SchoolStatus.ACTIVE))
        self.assertEqual(self.school.paid_until, term_ends(1))

    def test_full_price_after_the_founding_terms(self):
        GoLive.objects.filter(pk=self.go_live.pk).update(founding_until=timezone.now() - timedelta(days=1))
        self.go_live.refresh_from_db()
        self.pick("month")
        self.go_live.refresh_from_db()
        self.assertEqual(self.go_live.amount_due, 24_000)

    def test_older_schools_never_lapse(self):
        School.all_objects.filter(pk=self.school.pk).update(status=SchoolStatus.ACTIVE, paid_until=None)
        self.school.refresh_from_db()
        self.assertFalse(golive.lapse(self.school))


class PlanPickerTests(TestCase):
    def setUp(self):
        open_setup()
        self.school, self.owner, self.go_live = setup_school(students=100, fee=150_000)
        golive.price(self.go_live)

    def test_the_owner_gets_the_picker_on_locked_links(self):
        self.client.force_login(self.owner)
        page = self.client.get(reverse("students:student_list"))
        self.assertContains(page, 'id="plan-picker"')
        self.assertContains(page, reverse("payments:record"))
        self.assertContains(page, reverse("founding:choose_pass"))
        # Founding prices, with the full ones struck through. The pop-up keeps
        # to three passes; the Week pass is on the Me tab.
        for price in ("₦14,400", "₦36,000", "₦96,000", "<s", "₦160,000", "Most popular", "No thanks"):
            self.assertContains(page, price)
        self.assertNotContains(page, "₦6,000")

    def test_the_me_tab_has_every_pass(self):
        self.client.force_login(self.owner)
        page = self.client.get(reverse("core:me"))
        self.assertContains(page, 'id="pass"')
        for price in ("₦6,000", "₦14,400", "₦36,000", "₦96,000", "Save 69%", "Best value"):
            self.assertContains(page, price)

    def test_the_me_tab_shows_the_live_pass(self):
        golive.choose_pass(self.go_live, "term")
        golive.make_live(self.go_live.pk, "test")
        self.client.force_login(self.owner)
        page = self.client.get(reverse("core:me"))
        self.assertContains(page, "1 Term pass")
        self.assertNotContains(page, 'id="pass"')

    def test_other_staff_get_no_picker(self):
        bursar = User.objects.create_user(
            "bursar-picker", password="pw-long-enough-123", role=Role.BURSAR, school=self.school,
        )
        self.client.force_login(bursar)
        self.assertNotContains(self.client.get(reverse("students:student_list")), 'id="plan-picker"')

    def test_no_picker_once_live(self):
        School.all_objects.filter(pk=self.school.pk).update(status=SchoolStatus.ACTIVE)
        GoLive.objects.filter(pk=self.go_live.pk).update(status=GoLiveStatus.LIVE)
        self.client.force_login(self.owner)
        self.assertNotContains(self.client.get(reverse("students:student_list")), 'id="plan-picker"')
