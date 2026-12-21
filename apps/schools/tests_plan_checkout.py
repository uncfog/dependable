"""Paying for a plan by bank transfer.

What must hold:

* only the school's owner can see the plan screens or place an order; a
  principal gets a 403, not a price list;
* only the plans that can be bought from the screen create an order, and an
  order is never created without bank details to pay into;
* reporting a transfer changes the order and nothing else; the school's plan
  does not move until the platform owner confirms the money;
* one school cannot read another school's order;
* confirming an order in the admin is what moves the plan, and it does so once,
  and only when the amount received covers the amount due;
* an order holds its price for PLAN_ORDER_VALID_DAYS; after that it is replaced at
  today's price and can't be reported, and a late payment needs today's price.
"""

from __future__ import annotations

from datetime import timedelta

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.messages.storage.cookie import CookieStorage
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.core.roles import Role

from . import billing
from .admin import PlanOrderAdmin
from .models import Plan, PlanOrder, PlanPrice, School, SchoolStatus

User = get_user_model()

BANK = {
    "BILLING_BANK_NAME": "Test Bank",
    "BILLING_ACCOUNT_NAME": "Dependable Ltd",
    "BILLING_ACCOUNT_NUMBER": "0123456789",
}


def _order(school, plan=Plan.STARTER, amount=45_000, reference="PLN-TESTORDER1", **extra):
    return PlanOrder.all_objects.create(
        school=school, plan=plan, amount_naira=amount, reference=reference, **extra
    )


@override_settings(**BANK)
class PlanCheckoutTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.school = School.all_objects.create(name="Sunrise Academy", plan=Plan.TRIAL)
        cls.owner = User.objects.create_user(
            "plan.owner", password="pw", role=Role.SCHOOL_OWNER, school=cls.school
        )
        cls.principal = User.objects.create_user(
            "plan.principal", password="pw", role=Role.PRINCIPAL, school=cls.school
        )
        cls.other_school = School.all_objects.create(name="Other Academy")
        cls.other_owner = User.objects.create_user(
            "other.owner", password="pw", role=Role.SCHOOL_OWNER, school=cls.other_school
        )

    def test_the_owner_sees_the_plans_with_their_prices(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("billing:checkout"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "₦45,000")
        self.assertContains(response, "₦180,000")

    def test_a_principal_cannot_open_the_plan_screens(self):
        self.client.force_login(self.principal)

        self.assertEqual(self.client.get(reverse("billing:checkout")).status_code, 403)
        self.assertFalse(PlanOrder.all_objects.exists())

    def test_a_paid_plan_creates_one_order_and_reuses_it(self):
        self.client.force_login(self.owner)

        response = self.client.post(reverse("billing:checkout"), {"plan": Plan.GROWTH})

        order = PlanOrder.all_objects.get()
        self.assertEqual(order.plan, Plan.GROWTH)
        self.assertEqual(order.amount_naira, 90_000)
        self.assertEqual(order.status, PlanOrder.Status.AWAITING_TRANSFER)
        self.assertRedirects(response, reverse("billing:order", args=[order.reference]))

        self.client.post(reverse("billing:checkout"), {"plan": Plan.GROWTH})
        self.assertEqual(PlanOrder.all_objects.count(), 1)

    def test_plans_that_cannot_be_bought_create_no_order(self):
        self.client.force_login(self.owner)

        for plan in (Plan.FREE, Plan.ENTERPRISE, Plan.TRIAL, "not-a-plan"):
            self.client.post(reverse("billing:checkout"), {"plan": plan})

        self.assertFalse(PlanOrder.all_objects.exists())

    def test_the_plan_the_school_is_already_on_cannot_be_bought_again(self):
        self.school.plan = Plan.STARTER
        self.school.save()
        self.client.force_login(self.owner)

        self.client.post(reverse("billing:checkout"), {"plan": Plan.STARTER})

        self.assertFalse(PlanOrder.all_objects.exists())

    @override_settings(BILLING_BANK_NAME="")
    def test_no_order_is_taken_without_bank_details(self):
        self.client.force_login(self.owner)

        self.client.post(reverse("billing:checkout"), {"plan": Plan.STARTER})

        self.assertFalse(PlanOrder.all_objects.exists())

    def test_the_order_page_shows_the_bank_details_and_the_reference(self):
        _order(self.school)
        self.client.force_login(self.owner)

        response = self.client.get(reverse("billing:order", args=["PLN-TESTORDER1"]))

        self.assertContains(response, "Test Bank")
        self.assertContains(response, "0123456789")
        self.assertContains(response, "PLN-TESTORDER1")

    def test_reporting_a_transfer_changes_only_the_order(self):
        _order(self.school)
        self.client.force_login(self.owner)

        self.client.post(reverse("billing:order_reported", args=["PLN-TESTORDER1"]))

        order = PlanOrder.all_objects.get()
        self.assertEqual(order.status, PlanOrder.Status.TRANSFER_REPORTED)
        self.assertIsNotNone(order.transfer_reported_at)
        self.school.refresh_from_db()
        self.assertEqual(self.school.plan, Plan.TRIAL)

    def test_reporting_twice_keeps_the_first_time(self):
        _order(self.school)
        self.client.force_login(self.owner)

        self.client.post(reverse("billing:order_reported", args=["PLN-TESTORDER1"]))
        first = PlanOrder.all_objects.get().transfer_reported_at
        self.client.post(reverse("billing:order_reported", args=["PLN-TESTORDER1"]))

        self.assertEqual(PlanOrder.all_objects.get().transfer_reported_at, first)

    def test_another_schools_order_is_not_found(self):
        _order(self.other_school)
        self.client.force_login(self.owner)

        response = self.client.get(reverse("billing:order", args=["PLN-TESTORDER1"]))

        self.assertEqual(response.status_code, 404)


class ConfirmPlanPaymentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.school = School.all_objects.create(name="Bright Future", plan=Plan.TRIAL)

    def _confirm(self, orders):
        request = RequestFactory().post("/admin/schools/planorder/")
        request._messages = CookieStorage(request)
        PlanOrderAdmin(PlanOrder, admin.site).mark_paid_and_activate(
            request, PlanOrder.all_objects.filter(pk__in=[o.pk for o in orders])
        )

    def test_confirming_moves_the_school_onto_the_plan_it_paid_for(self):
        order = _order(
            self.school, plan=Plan.PROFESSIONAL, amount=180_000, amount_received_naira=180_000
        )

        self._confirm([order])

        self.school.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(self.school.plan, Plan.PROFESSIONAL)
        self.assertEqual(self.school.status, SchoolStatus.ACTIVE)
        self.assertEqual(order.status, PlanOrder.Status.PAID)
        self.assertIsNotNone(order.paid_at)

    def test_confirming_twice_does_not_move_the_school_again(self):
        order = _order(self.school, amount_received_naira=45_000)
        self._confirm([order])
        first = PlanOrder.all_objects.get().paid_at
        self.assertIsNotNone(first)

        self._confirm([order])

        self.assertEqual(PlanOrder.all_objects.get().paid_at, first)

    def test_a_cancelled_order_is_never_confirmed(self):
        order = _order(self.school, status=PlanOrder.Status.CANCELLED, amount_received_naira=45_000)

        self._confirm([order])

        self.school.refresh_from_db()
        self.assertEqual(self.school.plan, Plan.TRIAL)
        order.refresh_from_db()
        self.assertEqual(order.status, PlanOrder.Status.CANCELLED)

    def test_the_admin_action_holds_an_order_with_no_or_too_little_money_received(self):
        nothing = _order(self.school, reference="PLN-NOTHING")
        short = _order(self.school, reference="PLN-SHORT", amount_received_naira=44_999)

        self._confirm([nothing, short])

        self.school.refresh_from_db()
        self.assertEqual(self.school.plan, Plan.TRIAL)
        self.assertEqual(
            set(PlanOrder.all_objects.values_list("status", flat=True)),
            {PlanOrder.Status.AWAITING_TRANSFER},
        )

    def test_the_amount_received_is_editable_only_while_the_order_is_open(self):
        model_admin = PlanOrderAdmin(PlanOrder, admin.site)
        open_order = _order(self.school)
        paid = _order(self.school, reference="PLN-PAID", status=PlanOrder.Status.PAID)
        self.assertNotIn("amount_received_naira", model_admin.get_readonly_fields(None, open_order))
        self.assertIn("amount_received_naira", model_admin.get_readonly_fields(None, paid))
        self.assertIn("amount_naira", model_admin.get_readonly_fields(None, open_order))

    def test_the_admin_cannot_add_an_order_by_hand(self):
        self.assertFalse(PlanOrderAdmin(PlanOrder, admin.site).has_add_permission(None))


@override_settings(**BANK, PLAN_ORDER_VALID_DAYS=7)
class OrderExpiryTests(TestCase):
    """An order holds its price for a week; after that it can't be used to pay the old price."""

    @classmethod
    def setUpTestData(cls):
        cls.school = School.all_objects.create(name="Sunrise Academy", plan=Plan.TRIAL)
        cls.owner = User.objects.create_user(
            "exp.owner", password="pw", role=Role.SCHOOL_OWNER, school=cls.school
        )

    def setUp(self):
        self.client.force_login(self.owner)

    def _age(self, order, days):
        PlanOrder.all_objects.filter(pk=order.pk).update(
            created_at=timezone.now() - timedelta(days=days)
        )
        order.refresh_from_db()
        return order

    def _raise_growth_price(self, price):
        PlanPrice.objects.update_or_create(
            plan=Plan.GROWTH,
            defaults={"price_naira": price, "students_label": "Up to 600 students", "max_students": 600},
        )

    def test_a_fresh_order_is_reused_at_its_price(self):
        order = _order(self.school, plan=Plan.GROWTH, amount=90_000)
        self._age(order, 6)
        self._raise_growth_price(120_000)
        self.client.post(reverse("billing:checkout"), {"plan": Plan.GROWTH})
        self.assertEqual(PlanOrder.all_objects.count(), 1)

    def test_an_expired_order_is_cancelled_and_replaced_at_todays_price(self):
        old = self._age(_order(self.school, plan=Plan.GROWTH, amount=90_000), 8)
        self._raise_growth_price(120_000)

        self.client.post(reverse("billing:checkout"), {"plan": Plan.GROWTH})

        old.refresh_from_db()
        self.assertEqual(old.status, PlanOrder.Status.CANCELLED)
        new = PlanOrder.all_objects.exclude(pk=old.pk).get()
        self.assertEqual(new.amount_naira, 120_000)
        self.assertEqual(new.status, PlanOrder.Status.AWAITING_TRANSFER)

    def test_an_expired_order_cannot_be_reported_and_says_so(self):
        order = self._age(_order(self.school), 8)
        self.client.post(reverse("billing:order_reported", args=[order.reference]))
        order.refresh_from_db()
        self.assertEqual(order.status, PlanOrder.Status.AWAITING_TRANSFER)
        response = self.client.get(reverse("billing:order", args=[order.reference]))
        self.assertContains(response, "This order expired")
        self.assertNotContains(response, "I have sent the transfer")
        self.assertNotContains(response, "0123456789")

    def test_the_order_page_shows_the_orders_own_amount(self):
        _order(self.school, plan=Plan.GROWTH, amount=90_000)
        self._raise_growth_price(120_000)
        response = self.client.get(reverse("billing:order", args=["PLN-TESTORDER1"]))
        self.assertContains(response, "90,000")
        self.assertNotContains(response, "120,000")

    def test_a_transfer_reported_in_time_keeps_its_price_however_late_it_lands(self):
        order = _order(
            self.school, plan=Plan.GROWTH, amount=90_000,
            status=PlanOrder.Status.TRANSFER_REPORTED,
        )
        order = self._age(order, 30)
        PlanOrder.all_objects.filter(pk=order.pk).update(
            transfer_reported_at=order.created_at + timedelta(days=2)
        )
        order.refresh_from_db()
        self._raise_growth_price(120_000)

        self.assertFalse(billing.is_expired(order))
        self.assertEqual(billing.amount_due(order), 90_000)
        self.assertIs(billing.confirm_order(order, 90_000), billing.ConfirmResult.CONFIRMED)

    def test_a_late_payment_on_an_expired_order_needs_todays_price(self):
        order = self._age(_order(self.school, plan=Plan.GROWTH, amount=90_000), 8)
        self._raise_growth_price(120_000)

        self.assertEqual(billing.amount_due(order), 120_000)
        self.assertIs(billing.confirm_order(order, 90_000), billing.ConfirmResult.SHORT)
        self.assertIs(billing.confirm_order(order, 120_000), billing.ConfirmResult.CONFIRMED)

    def test_a_late_payment_never_needs_less_than_the_order(self):
        order = self._age(_order(self.school, plan=Plan.GROWTH, amount=90_000), 8)
        self._raise_growth_price(60_000)
        self.assertEqual(billing.amount_due(order), 90_000)
