"""Plans & billing for the platform owner, and the plan section in account settings."""

from __future__ import annotations

from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import User
from apps.core.navigation import nav_for
from apps.core.roles import Role
from apps.schools.models import (
    Branch, Plan, PlanOrder, PlanPrice, PlanPriceChange, School, SchoolStatus,
)
from apps.schools.plans import offers


@override_settings(
    BILLING_BANK_NAME="Test Bank", BILLING_ACCOUNT_NAME="Test Ltd", BILLING_ACCOUNT_NUMBER="0123456789"
)
class PlatformBillingTests(TestCase):
    def setUp(self):
        self.school = School.objects.create(name="Riverbank", slug="riverbank", plan=Plan.TRIAL,
                                            status=SchoolStatus.TRIALING)
        Branch.objects.create(school=self.school, name="Main")
        self.platform = User.objects.create_user(
            username="platform", password="x-pass-123!", role=Role.PLATFORM_OWNER
        )
        self.owner = User.objects.create_user(
            username="owner", password="x-pass-123!", role=Role.SCHOOL_OWNER, school=self.school
        )
        self.order = PlanOrder.all_objects.create(
            school=self.school, plan=Plan.STARTER, amount_naira=45_000, reference="PLN-T1",
            status=PlanOrder.Status.TRANSFER_REPORTED,
        )

    def test_the_nav_item_is_live_for_the_platform_owner(self):
        items = {i.label: i for s in nav_for(Role.PLATFORM_OWNER, "/") for i in s.items}
        self.assertTrue(items["Plans & billing"].available)
        self.assertEqual(items["Plans & billing"].href, reverse("core:platform_billing"))

    def test_the_page_shows_the_pass_prices_and_an_open_older_transfer(self):
        self.client.force_login(self.platform)
        response = self.client.get(reverse("core:platform_billing"))
        self.assertEqual(response.status_code, 200)
        # Tier 1 (₦45,000 a term) at the founding price, full price struck through.
        for text in ("Pass prices", "1 Week", "3 Terms", "₦4,500", "₦27,000", "₦45,000", "₦72,000", "₦120,000",
                     "40% off", "founding places left"):
            self.assertContains(response, text)
        # An order from the older plan checkout still shows until it is settled.
        self.assertContains(response, "PLN-T1")
        self.assertContains(response, "Riverbank")

    def test_schools_from_before_passes_are_listed(self):
        self.client.force_login(self.platform)
        response = self.client.get(reverse("core:platform_billing"))
        self.assertContains(response, "Schools from before passes")
        self.assertContains(response, "Trial")

    def test_no_older_checkout_section_once_nothing_is_open(self):
        self.order.status = PlanOrder.Status.CANCELLED
        self.order.save()
        self.client.force_login(self.platform)
        self.assertNotContains(self.client.get(reverse("core:platform_billing")), "Older plan checkout")

    def test_links_to_the_pricing_page_and_the_tier_settings(self):
        self.client.force_login(self.platform)
        response = self.client.get(reverse("core:platform_billing"))
        self.assertContains(response, f'href="{reverse("pricing")}"')
        self.assertContains(response, f'href="{reverse("admin:app_list", args=["founding"])}"')
        self.assertContains(response, "Tiers &amp; passes")

    def test_a_school_owner_cannot_open_it_or_confirm(self):
        self.client.force_login(self.owner)
        self.assertNotEqual(self.client.get(reverse("core:platform_billing")).status_code, 200)
        self.client.post(reverse("core:platform_billing_confirm", args=[self.order.pk]))
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, PlanOrder.Status.TRANSFER_REPORTED)

    def test_confirming_switches_the_plan_once(self):
        self.client.force_login(self.platform)
        url = reverse("core:platform_billing_confirm", args=[self.order.pk])
        self.client.post(url, {"amount_received": "45,000"})
        self.order.refresh_from_db()
        self.school.refresh_from_db()
        self.assertEqual(self.order.status, PlanOrder.Status.PAID)
        self.assertEqual(self.order.amount_received_naira, 45_000)
        self.assertEqual(self.school.plan, Plan.STARTER)
        self.assertEqual(self.school.status, SchoolStatus.ACTIVE)
        paid_at = self.order.paid_at
        self.client.post(url, {"amount_received": "45000"})
        self.order.refresh_from_db()
        self.assertEqual(self.order.paid_at, paid_at)

    def test_the_platform_owner_can_preview_the_landing_page_and_nobody_else(self):
        self.client.force_login(self.platform)
        response = self.client.get(reverse("core:landing") + "?preview=1")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "The School Office Made Easy")
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("core:landing") + "?preview=1").status_code, 302)

    def test_a_school_owner_sees_their_plan_in_account_settings(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("accounts:settings"))
        self.assertContains(response, "Plan and billing")
        self.assertContains(response, f'href="{reverse("billing:checkout")}"')
        self.assertContains(response, "PLN-T1")

    def test_the_platform_owner_has_no_plan_section(self):
        self.client.force_login(self.platform)
        self.assertNotContains(self.client.get(reverse("accounts:settings")), "Plan and billing")

    def test_each_school_going_live_is_listed_with_its_pass(self):
        from apps.founding import golive
        from apps.founding.models import GoLive

        School.objects.filter(pk=self.school.pk).update(status=SchoolStatus.SETUP)
        go_live = GoLive.objects.create(school=self.school, tier=1, term_price=45_000)
        golive.choose_pass(go_live, "term")
        self.client.force_login(self.platform)
        response = self.client.get(reverse("core:platform_billing"))
        self.assertContains(response, "Schools and their passes")
        self.assertContains(response, "Term")
        self.assertContains(response, "₦27,000")


@override_settings(
    BILLING_BANK_NAME="Test Bank", BILLING_ACCOUNT_NAME="Test Ltd", BILLING_ACCOUNT_NUMBER="0123456789"
)
class EditablePriceTests(TestCase):
    def setUp(self):
        self.school = School.objects.create(name="Hilltop", slug="hilltop", plan=Plan.FREE,
                                            status=SchoolStatus.ACTIVE)
        Branch.objects.create(school=self.school, name="Main")
        self.platform = User.objects.create_user(
            username="platform2", password="x-pass-123!", role=Role.PLATFORM_OWNER
        )
        self.owner = User.objects.create_user(
            username="owner2", password="x-pass-123!", role=Role.SCHOOL_OWNER, school=self.school
        )

    def post_prices(self, **changes):
        data = {}
        for offer in offers():
            data[f"{offer.plan}-price_naira"] = "" if offer.price_naira is None else offer.price_naira
            data[f"{offer.plan}-students_label"] = offer.students
            data[f"{offer.plan}-max_students"] = "" if offer.max_students is None else offer.max_students
        data.update(changes)
        return self.client.post(reverse("core:platform_prices"), data)

    def test_the_migration_seeded_todays_prices(self):
        self.assertEqual([(o.plan, o.price_naira) for o in offers()], [
            ("free", 0), ("starter", 45000), ("growth", 90000), ("professional", 180000),
            ("enterprise", None),
        ])

    def test_a_new_price_reaches_the_price_cards_and_the_checkout_and_is_logged(self):
        self.client.force_login(self.platform)
        self.assertRedirects(self.post_prices(**{"starter-price_naira": "50000"}),
                             reverse("core:platform_billing"))
        change = PlanPriceChange.objects.get()
        self.assertIn("₦45,000 to ₦50,000", change.summary)
        self.assertEqual(change.changed_by, self.platform)

        self.client.force_login(self.owner)
        self.client.post(reverse("billing:checkout"), {"plan": Plan.STARTER})
        self.assertEqual(PlanOrder.objects.get(plan=Plan.STARTER).amount_naira, 50_000)

    def test_an_open_order_keeps_the_price_it_was_placed_at(self):
        self.client.force_login(self.owner)
        self.client.post(reverse("billing:checkout"), {"plan": Plan.GROWTH})
        self.client.force_login(self.platform)
        self.post_prices(**{"growth-price_naira": "99000"})
        self.assertEqual(PlanOrder.objects.get(plan=Plan.GROWTH).amount_naira, 90_000)

    def test_a_blank_price_is_quoted_and_cannot_be_bought(self):
        self.client.force_login(self.platform)
        self.post_prices(**{"professional-price_naira": ""})
        self.client.force_login(self.owner)
        self.client.post(reverse("billing:checkout"), {"plan": Plan.PROFESSIONAL})
        self.assertFalse(PlanOrder.objects.filter(plan=Plan.PROFESSIONAL).exists())

    def test_the_free_plan_stays_free(self):
        self.client.force_login(self.platform)
        response = self.post_prices(**{"free-price_naira": "1000"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(PlanPrice.objects.get(plan=Plan.FREE).price_naira, 0)

    def test_nobody_else_can_edit_prices(self):
        self.client.force_login(self.owner)
        self.post_prices(**{"starter-price_naira": "1"})
        self.assertEqual(PlanPrice.objects.get(plan=Plan.STARTER).price_naira, 45_000)
        self.assertFalse(PlanPriceChange.objects.exists())


@override_settings(
    BILLING_BANK_NAME="Test Bank", BILLING_ACCOUNT_NAME="Test Ltd", BILLING_ACCOUNT_NUMBER="0123456789"
)
class ConfirmAmountTests(TestCase):
    """The platform owner types what arrived; less than is due changes nothing."""

    def setUp(self):
        self.school = School.objects.create(name="Riverbank", slug="riverbank", plan=Plan.TRIAL,
                                            status=SchoolStatus.TRIALING)
        self.platform = User.objects.create_user(
            username="platform", password="x-pass-123!", role=Role.PLATFORM_OWNER
        )
        self.order = PlanOrder.all_objects.create(
            school=self.school, plan=Plan.GROWTH, amount_naira=90_000, reference="PLN-T2",
            status=PlanOrder.Status.TRANSFER_REPORTED,
        )
        self.client.force_login(self.platform)
        self.url = reverse("core:platform_billing_confirm", args=[self.order.pk])

    def assertNotConfirmed(self):
        self.order.refresh_from_db()
        self.school.refresh_from_db()
        self.assertEqual(self.order.status, PlanOrder.Status.TRANSFER_REPORTED)
        self.assertIsNone(self.order.amount_received_naira)
        self.assertEqual(self.school.plan, Plan.TRIAL)

    def test_a_short_payment_is_not_confirmed(self):
        response = self.client.post(self.url, {"amount_received": "9000"}, follow=True)
        self.assertNotConfirmed()
        self.assertContains(response, "needs ₦90,000")

    def test_no_amount_or_a_garbled_one_is_not_confirmed(self):
        for value in (None, "", "ninety thousand", "-90000", "90000.50"):
            data = {} if value is None else {"amount_received": value}
            self.client.post(self.url, data)
            self.assertNotConfirmed()

    def test_the_full_amount_or_more_confirms(self):
        self.client.post(self.url, {"amount_received": "₦90,000.00"})
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, PlanOrder.Status.PAID)
        self.assertEqual(self.order.amount_received_naira, 90_000)

    def test_the_screen_asks_for_the_amount_without_filling_it_in(self):
        response = self.client.get(reverse("core:platform_billing"))
        self.assertContains(response, 'name="amount_received"')
        self.assertNotContains(response, 'value="90000"')
