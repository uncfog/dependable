"""Passes for every school: schools from before passes, and the switch.

What must hold: a school that was on SchoolCord before passes is free until the
date in Pioneer settings, then picks a pass on its next visit like a new school
(founding price, no founding place needed); a blank date leaves it on its old
plan; the platform owner can turn passes off for one school (free on purpose,
unlocked now) and on again, and can end a school's free time now to see what it
sees.
"""

from __future__ import annotations

import datetime
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.core.roles import Role
from apps.schools.models import School, SchoolStatus

from . import golive
from .models import GoLive, GoLiveStatus
from .places import places_taken
from .tests_golive import open_setup, setup_school

User = get_user_model()

YESTERDAY = lambda: timezone.localdate() - timedelta(days=1)  # noqa: E731
NEXT_WEEK = lambda: timezone.localdate() + timedelta(days=7)  # noqa: E731


class ForgetTheDate:
    """The free-until date is cached; a rolled-back test must not leave it behind."""

    def setUp(self):
        super().setUp()
        from django.core.cache import cache

        from .models import OLDER_FREE_UNTIL_KEY

        cache.delete(OLDER_FREE_UNTIL_KEY)
        self.addCleanup(cache.delete, OLDER_FREE_UNTIL_KEY)


def older_school(name="Mum's Academy", status=SchoolStatus.ACTIVE):
    """A school from before passes: active, no go-live, no end date."""
    school = School.all_objects.create(name=name, status=status)
    owner = User.objects.create_user(
        f"older{school.pk}", password="pw-long-enough-123", role=Role.SCHOOL_OWNER, school=school,
    )
    return school, owner


class FreeTimeTests(ForgetTheDate, TestCase):
    def test_free_until_the_date_with_a_banner(self):
        open_setup(older_schools_free_until=NEXT_WEEK())
        school, owner = older_school()
        self.client.force_login(owner)
        page = self.client.get(reverse("students:student_list"))
        school.refresh_from_db()
        self.assertEqual(school.status, SchoolStatus.ACTIVE)
        self.assertContains(page, "Free until")
        self.assertContains(page, "40% off")
        self.assertFalse(GoLive.objects.filter(school=school).exists())

    def test_after_the_date_it_picks_a_pass(self):
        open_setup(older_schools_free_until=YESTERDAY())
        for status in (SchoolStatus.ACTIVE, SchoolStatus.TRIALING):
            school, owner = older_school(name=f"Older {status}", status=status)
            self.client.force_login(owner)
            page = self.client.get(reverse("students:student_list"))
            school.refresh_from_db()
            self.assertEqual(school.status, SchoolStatus.SETUP)
            go_live = GoLive.objects.get(school=school)
            self.assertTrue(go_live.joined_before_passes)
            self.assertEqual(go_live.status, GoLiveStatus.SETUP)
            self.assertContains(page, "Free time ended")
            self.assertContains(page, 'id="plan-picker"')
            # Never imported: priced at the first tier, founding price.
            go_live.refresh_from_db()
            self.assertEqual(go_live.tier, 1)

    def test_a_blank_date_leaves_older_schools_alone(self):
        open_setup(older_schools_free_until=None)
        school, owner = older_school()
        self.client.force_login(owner)
        page = self.client.get(reverse("students:student_list"))
        school.refresh_from_db()
        self.assertEqual(school.status, SchoolStatus.ACTIVE)
        self.assertNotContains(page, "Free until")

    def test_free_on_purpose_is_never_moved(self):
        open_setup(older_schools_free_until=YESTERDAY())
        school, owner = older_school()
        School.all_objects.filter(pk=school.pk).update(passes_on=False)
        self.client.force_login(owner)
        page = self.client.get(reverse("students:student_list"))
        school.refresh_from_db()
        self.assertEqual(school.status, SchoolStatus.ACTIVE)
        self.assertFalse(GoLive.objects.filter(school=school).exists())
        self.assertNotContains(page, "Free until")

    def test_an_older_school_needs_no_founding_place(self):
        open_setup(older_schools_free_until=YESTERDAY(), total_places=0)
        school, _ = older_school()
        self.assertTrue(golive.move_onto_passes(school))
        go_live = GoLive.objects.get(school=school)
        golive.price(go_live)
        golive.choose_pass(go_live, "term")
        go_live = golive.make_live(go_live.pk, "test")
        self.assertEqual(go_live.status, GoLiveStatus.LIVE)
        self.assertEqual(places_taken(), 0)
        school.refresh_from_db()
        self.assertEqual(school.status, SchoolStatus.ACTIVE)
        self.assertIsNotNone(school.paid_until)


class SwitchTests(ForgetTheDate, TestCase):
    def setUp(self):
        super().setUp()
        open_setup(older_schools_free_until=NEXT_WEEK())
        self.platform = User.objects.create_user(
            "platform-passes", password="pw-long-enough-123", role=Role.PLATFORM_OWNER,
        )
        self.client.force_login(self.platform)

    def post(self, school, **data):
        return self.client.post(reverse("core:school_passes", args=[school.pk]), data)

    def test_the_school_screen_shows_the_switch(self):
        school, _ = older_school()
        page = self.client.get(reverse("core:platform_school", args=[school.pk]))
        self.assertContains(page, "Passes and lock")
        self.assertContains(page, "free until")
        self.assertContains(page, "Start passes now")
        self.assertContains(page, "Keep free")

    def test_start_passes_now_locks_an_older_school_today(self):
        school, owner = older_school()
        self.post(school, start="now")
        school.refresh_from_db()
        self.assertEqual(school.status, SchoolStatus.SETUP)
        self.assertTrue(GoLive.objects.get(school=school).joined_before_passes)

    def test_keep_free_unlocks_now_and_turning_on_locks_again(self):
        school, _ = older_school()
        self.post(school, start="now")
        self.post(school, passes="off")
        school.refresh_from_db()
        self.assertEqual((school.passes_on, school.status), (False, SchoolStatus.ACTIVE))
        self.post(school, passes="on")
        school.refresh_from_db()
        self.assertEqual((school.passes_on, school.status), (True, SchoolStatus.SETUP))

    def test_a_new_school_in_setup_can_be_kept_free(self):
        school, _, _ = setup_school()
        self.post(school, passes="off")
        school.refresh_from_db()
        self.assertEqual(school.status, SchoolStatus.ACTIVE)

    def test_a_pass_that_ends_while_free_is_not_lapsed(self):
        school, _, go_live = setup_school()
        golive.price(go_live)
        golive.choose_pass(go_live, "week")
        golive.make_live(go_live.pk, "test")
        golive.set_passes(School.all_objects.get(pk=school.pk), False)
        school.refresh_from_db()
        later = school.paid_until + timedelta(days=1)
        self.assertFalse(golive.lapse(school, later))

    def test_only_the_platform_owner_flips_it(self):
        school, owner = older_school()
        self.client.force_login(owner)
        self.assertEqual(self.post(school, passes="off").status_code, 403)
        school.refresh_from_db()
        self.assertTrue(school.passes_on)

    def test_billing_lists_older_schools_with_their_date(self):
        school, _ = older_school()
        kept, _ = older_school(name="Partner School")
        School.all_objects.filter(pk=kept.pk).update(passes_on=False)
        page = self.client.get(reverse("core:platform_billing"))
        self.assertContains(page, "Free on purpose")
        self.assertContains(page, f"From {NEXT_WEEK():%-d %b}")


class LandingPriceTests(TestCase):
    def test_the_price_is_on_go_live_not_sign_up_or_the_front_page(self):
        open_setup()
        front = self.client.get(reverse("core:landing"))
        self.assertNotContains(front, "<small>/week</small>")
        self.assertNotContains(front, "Starter")
        signup = self.client.get(reverse("core:signup"))
        self.assertNotContains(signup, "<small>/week</small>")
        self.assertNotContains(signup, "Small schools from")

        # Go live shows the school's own tier, not the general starting price.
        _, owner, go_live = setup_school(students=100, fee=300_000)  # ₦30M a term: tier 2
        golive.price(go_live)
        self.client.force_login(owner)
        page = self.client.get(reverse("founding:go_live"))
        self.assertContains(page, "Tier 2 &middot; set by your school&rsquo;s fees")
        self.assertContains(page, "₦6,000</span><small>/week</small>")  # tier 2 week, 40% off
        self.assertContains(page, "40% off for founding schools")
        self.assertContains(page, f'href="{reverse("pricing")}"')


class PricePageTests(TestCase):
    def setUp(self):
        open_setup()

    def test_the_honest_line_and_what_is_free(self):
        page = self.client.get(reverse("pricing"))
        self.assertContains(page, "Every tier includes every feature. You pay by your school&#x27;s size.")
        for text in ("Free in setup", "Results and report cards",
                     "With a pass", "Record and confirm payments", "data-swipe-dots"):
            self.assertContains(page, text)
        for n in range(1, 6):
            self.assertContains(page, f'id="tier-{n}"')

    def test_a_visitor_taps_through_to_sign_up(self):
        page = self.client.get(reverse("pricing"))
        self.assertContains(page, f'<a href="{reverse("core:signup")}" class="tier-plan price-card"', count=5)
        self.assertNotContains(page, reverse("founding:checkout", args=[1]))

    def test_an_owner_taps_through_to_checkout_and_sees_their_tier(self):
        _, owner, go_live = setup_school(students=100, fee=150_000)
        golive.price(go_live)
        self.client.force_login(owner)
        page = self.client.get(reverse("pricing"))
        for n in range(1, 6):
            self.assertContains(page, f'href="{reverse("founding:checkout", args=[n])}"')
        self.assertContains(page, "Your tier", count=1)
        # The tap lands on the checkout at the school's own tier.
        checkout = self.client.get(reverse("founding:checkout", args=[4]))
        self.assertContains(checkout, "so these are Tier 2 prices")

    def test_an_owner_sees_their_price_first_and_a_go_live_button(self):
        _, owner, go_live = setup_school(students=100, fee=150_000)
        golive.price(go_live)
        self.client.force_login(owner)
        html = self.client.get(reverse("pricing")).content.decode()
        self.assertIn('<p class="price-hero-label">Your price</p>', html)
        self.assertIn("<span>₦6,000</span><small>/week</small>", html)
        self.assertLess(html.index('id="tier-2"'), html.index('id="tier-1"'))
        self.assertIn(f'<a href="{reverse("founding:go_live")}" class="sc-pill sc-pill-mint price-go">Go live</a>', html)

    def test_other_staff_get_no_tap(self):
        school, _ = older_school()
        bursar = User.objects.create_user(
            "bursar-prices", password="pw-long-enough-123", role=Role.BURSAR, school=school,
        )
        self.client.force_login(bursar)
        page = self.client.get(reverse("pricing"))
        self.assertNotContains(page, reverse("founding:checkout", args=[1]))
        self.assertNotContains(page, f'<a href="{reverse("core:signup")}" class="tier-plan')
        self.assertContains(page, "Ask your proprietor to pick a pass.")
        self.assertNotContains(page, "price-go")


class MigrationDateTests(TestCase):
    def test_the_notice_date(self):
        from importlib import import_module

        migration = import_module("apps.founding.migrations.0016_passes_for_every_school")
        self.assertEqual(migration.FIRST_DAY_TO_PAY, datetime.date(2027, 1, 11))


class MePlansTests(ForgetTheDate, TestCase):
    def test_every_owner_sees_every_tier_on_me(self):
        open_setup()
        school, owner = older_school()
        School.all_objects.filter(pk=school.pk).update(passes_on=False)  # even free on purpose
        self.client.force_login(owner)
        page = self.client.get(reverse("core:me"))
        self.assertContains(page, 'id="plans"')
        for text in ("Tier 1", "Tier 5", "1 Week", "1 Month", "1 Term", "3 Terms", "₦4,500", "<s>₦7,500</s>"):
            self.assertContains(page, text)

    def test_the_school_tier_is_marked(self):
        open_setup()
        _, owner, go_live = setup_school(students=100, fee=150_000)
        golive.price(go_live)
        self.client.force_login(owner)
        self.assertContains(self.client.get(reverse("core:me")), "Your tier")

    def test_other_staff_see_no_plans(self):
        open_setup()
        school, _ = older_school()
        bursar = User.objects.create_user(
            "bursar-plans", password="pw-long-enough-123", role=Role.BURSAR, school=school,
        )
        self.client.force_login(bursar)
        self.assertNotContains(self.client.get(reverse("core:me")), 'id="plans"')


class CheckoutTests(ForgetTheDate, TestCase):
    def setUp(self):
        super().setUp()
        open_setup(older_schools_free_until=NEXT_WEEK())

    def checkout(self, user, tier=1):
        self.client.force_login(user)
        return self.client.get(reverse("founding:checkout", args=[tier]))

    def test_cards_lead_to_checkout(self):
        _, owner = older_school()
        self.client.force_login(owner)
        page = self.client.get(reverse("core:me"))
        self.assertContains(page, reverse("founding:checkout", args=[1]))
        self.assertContains(page, reverse("founding:checkout", args=[5]))

    def test_an_older_school_pays_early_and_stays_unlocked(self):
        school, owner = older_school()
        page = self.checkout(owner)
        self.assertContains(page, reverse("founding:choose_pass"))
        self.assertContains(page, "₦4,500")
        school.refresh_from_db()
        self.assertEqual(school.status, SchoolStatus.ACTIVE)  # not locked by looking
        self.client.post(reverse("founding:choose_pass"), {"pass": "term"})
        go_live = GoLive.objects.get(school=school)
        self.assertEqual(go_live.amount_due, 27_000)
        self.assertEqual(self.client.get(reverse("founding:go_live")).status_code, 200)
        # Still has its free time, and is shown it.
        self.assertContains(self.client.get(reverse("students:student_list")), "Free until")

    def test_an_early_checkout_left_unpaid_still_locks_after_the_date(self):
        school, owner = older_school()
        self.checkout(owner)
        open_setup(older_schools_free_until=YESTERDAY())
        self.client.get(reverse("students:student_list"))
        school.refresh_from_db()
        self.assertEqual(school.status, SchoolStatus.SETUP)

    def test_a_kept_free_school_can_pay_too(self):
        school, owner = older_school()
        School.all_objects.filter(pk=school.pk).update(passes_on=False)
        self.assertContains(self.checkout(owner), reverse("founding:choose_pass"))

    def test_another_tier_card_still_charges_its_own_tier(self):
        _, owner = older_school()
        page = self.checkout(owner, tier=4)
        self.assertContains(page, "so these are Tier 1 prices")
        self.assertContains(page, "₦4,500")
        self.assertNotContains(page, "₦250,000")

    def test_a_live_school_sees_its_pass(self):
        school, owner, go_live = setup_school()
        golive.price(go_live)
        golive.choose_pass(go_live, "term")
        golive.make_live(go_live.pk, "test")
        page = self.checkout(owner, tier=2)
        self.assertContains(page, "You&rsquo;re live")
        self.assertNotContains(page, reverse("founding:choose_pass"))

    def test_only_owners(self):
        school, _ = older_school()
        bursar = User.objects.create_user(
            "bursar-checkout", password="pw-long-enough-123", role=Role.BURSAR, school=school,
        )
        self.assertEqual(self.checkout(bursar).status_code, 404)
