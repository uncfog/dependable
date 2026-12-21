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
from .passes import passes_for, price_of
from .places import places_left
from .tests_golive import alert, open_setup, setup_school

User = get_user_model()


class PassPriceTests(TestCase):
    def test_tier_one_at_45000(self):
        prices = [p.price for p in passes_for(45_000)]
        self.assertEqual(prices, [7_500, 18_000, 45_000, 120_000])

    def test_rounded_to_the_nearest_100(self):
        self.assertEqual(
            [price_of(kind, 250_000) for kind in PassKind.values],
            [41_700, 100_000, 250_000, 666_700],
        )

    def test_no_price_no_passes(self):
        self.assertEqual(passes_for(None), [])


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
        self.assertEqual((self.go_live.pass_kind, self.go_live.amount_due), ("month", 24_000))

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
        self.assertEqual(match_alert(alert(10_000, "BRIGHT STAR ACADEMY")), AlertStatus.MATCHED)
        self.school.refresh_from_db()
        self.go_live.refresh_from_db()
        self.assertEqual((self.go_live.status, self.school.status), (GoLiveStatus.LIVE, SchoolStatus.ACTIVE))
        left = self.school.paid_until - timezone.now()
        self.assertTrue(timedelta(days=6, hours=23) < left <= timedelta(days=7))

    def test_the_slot_fee_no_longer_matches_once_a_pass_is_picked(self):
        self.pick("week")
        self.assertEqual(match_alert(alert(20_000, "BRIGHT STAR ACADEMY")), AlertStatus.UNMATCHED)

    def test_the_pass_ends_locks_again_keeps_the_place_and_renews(self):
        self.pick("week")
        match_alert(alert(10_000, "BRIGHT STAR ACADEMY"))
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
        self.pick("term")
        self.assertEqual(match_alert(alert(60_000, "BRIGHT STAR ACADEMY", when=timezone.now())), AlertStatus.MATCHED)
        self.school.refresh_from_db()
        self.go_live.refresh_from_db()
        self.assertEqual((self.go_live.status, self.school.status), (GoLiveStatus.LIVE, SchoolStatus.ACTIVE))
        self.assertGreater(self.school.paid_until, timezone.now() + timedelta(days=100))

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
        for price in ("₦10,000", "₦24,000", "₦60,000", "₦160,000"):
            self.assertContains(page, price)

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
