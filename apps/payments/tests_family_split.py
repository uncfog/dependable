"""Recording a family payment and sharing it between the children in one step.

The rules are payments.allocation.plan_split; the form saves the payment and its
shares together or not at all.
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from django.test import SimpleTestCase
from django.urls import reverse

from apps.families.models import Family, FamilyMembership
from apps.schools.models import SchoolModule

from . import allocation
from .models import Payment, PaymentStatus, PaymentTransaction
from .tests import PaymentsTestCase

D = Decimal


def child(pk, owed, oldest=None, name=None):
    return allocation.SplitChild(
        student=SimpleNamespace(pk=pk, full_name=name or f"Child {pk}"),
        owed=D(owed),
        oldest=oldest,
    )


class PlanSplitTests(SimpleTestCase):
    def test_oldest_first_clears_the_oldest_debt_then_the_next(self):
        kids = [child(1, "55000", oldest=(2026, 1)), child(2, "30000", oldest=(2025, 3))]
        self.assertEqual(
            allocation.plan_split("40000", kids, "oldest"), {2: D("30000"), 1: D("10000")}
        )

    def test_oldest_first_with_enough_for_everyone(self):
        kids = [child(1, "55000", oldest=(2026, 1)), child(2, "30000", oldest=(2025, 3))]
        self.assertEqual(
            allocation.plan_split("85000", kids, "oldest"), {2: D("30000"), 1: D("55000")}
        )

    def test_oldest_first_breaks_ties_by_the_larger_debt(self):
        kids = [child(1, "10000", oldest=(2026, 1)), child(2, "20000", oldest=(2026, 1))]
        self.assertEqual(allocation.plan_split("5000", kids, "oldest"), {2: D("5000")})

    def test_someone_who_owes_nothing_gets_nothing(self):
        kids = [child(1, "0"), child(2, "20000", oldest=(2026, 1))]
        self.assertEqual(allocation.plan_split("50000", kids, "oldest"), {2: D("20000")})

    def test_equally_splits_evenly(self):
        kids = [child(1, "50000"), child(2, "50000")]
        self.assertEqual(
            allocation.plan_split("60000", kids, "equal"), {1: D("30000"), 2: D("30000")}
        )

    def test_equally_never_gives_more_than_owed_and_reshares_the_rest(self):
        kids = [child(1, "10000"), child(2, "50000"), child(3, "50000")]
        self.assertEqual(
            allocation.plan_split("70000", kids, "equal"),
            {1: D("10000"), 2: D("30000"), 3: D("30000")},
        )

    def test_equally_gives_a_leftover_kobo_to_the_first_child(self):
        kids = [child(1, "50000"), child(2, "50000"), child(3, "50000")]
        shares = allocation.plan_split("100.00", kids, "equal")
        self.assertEqual(sum(shares.values()), D("100.00"))
        self.assertEqual(shares[1], D("33.34"))
        self.assertEqual(shares[2], D("33.33"))

    def test_more_than_everyone_owes_leaves_the_rest_unshared(self):
        kids = [child(1, "10000"), child(2, "20000")]
        for mode in ("oldest", "equal"):
            with self.subTest(mode=mode):
                shares = allocation.plan_split("50000", kids, mode)
                self.assertEqual(sum(shares.values()), D("30000"))

    def test_custom_takes_the_typed_amounts(self):
        kids = [child(1, "50000"), child(2, "50000")]
        self.assertEqual(
            allocation.plan_split("60000", kids, "custom", {1: D("45000"), 2: D("15000")}),
            {1: D("45000"), 2: D("15000")},
        )

    def test_custom_may_leave_some_unshared(self):
        kids = [child(1, "50000"), child(2, "50000")]
        self.assertEqual(
            allocation.plan_split("60000", kids, "custom", {1: D("10000"), 2: None}),
            {1: D("10000")},
        )

    def test_custom_refuses_more_than_a_child_owes(self):
        kids = [child(1, "5000", name="Ada Obi")]
        with self.assertRaisesMessage(allocation.SplitError, "Ada Obi owes"):
            allocation.plan_split("10000", kids, "custom", {1: D("6000")})

    def test_custom_refuses_more_than_was_received(self):
        kids = [child(1, "50000"), child(2, "50000")]
        with self.assertRaisesMessage(allocation.SplitError, "more than"):
            allocation.plan_split("10000", kids, "custom", {1: D("6000"), 2: D("6000")})

    def test_custom_refuses_a_negative_share(self):
        with self.assertRaisesMessage(allocation.SplitError, "negative"):
            allocation.plan_split("10000", [child(1, "5000")], "custom", {1: D("-1")})

    def test_nobody_ticked_or_nothing_received(self):
        with self.assertRaisesMessage(allocation.SplitError, "Tick at least one"):
            allocation.plan_split("10000", [], "oldest")
        with self.assertRaisesMessage(allocation.SplitError, "amount received"):
            allocation.plan_split("0", [child(1, "5000")], "oldest")

    def test_an_unknown_mode_is_refused(self):
        with self.assertRaisesMessage(allocation.SplitError, "Choose how"):
            allocation.plan_split("10000", [child(1, "5000")], "lottery")


class OneStepRecordTests(PaymentsTestCase):
    url = reverse("payments:shared_record")

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        SchoolModule.all_objects.create(school=cls.alpha, key="families", enabled=True)
        cls.family = Family.all_objects.create(
            school=cls.alpha, name="The Obis", contact_name="Mrs Obi", contact_phone="0803"
        )
        for kid in (cls.ada, cls.bola):
            FamilyMembership.all_objects.create(branch=cls.north, family=cls.family, student=kid)
        cls.other_family = Family.all_objects.create(school=cls.alpha, name="The Ezes")
        FamilyMembership.all_objects.create(
            branch=cls.north, family=cls.other_family, student=cls.chidi
        )

    def post(self, **extra):
        data = {
            "family": self.family.pk, "amount": "70000", "date_paid": "2026-01-05",
            "method": "transfer", "reference": "REF1", "payer_name": "", "note": "",
            "confirm_now": "on",
        }
        data.update(extra)
        return self.client.post(self.url, data)

    def test_the_page_lists_the_children_ticked_with_what_they_owe(self):
        self.client.force_login(self.bursar)
        response = self.client.get(self.url, {"family": self.family.pk})

        self.assertContains(response, "Who is this payment for?")
        self.assertContains(response, "How to share it")
        names = [c.student for c in response.context["split_children"]]
        self.assertEqual(set(names), {self.ada, self.bola})
        self.assertEqual(response.context["family_owed"], D("100000"))

    def test_record_and_share_oldest_first_in_one_step(self):
        self.client.force_login(self.bursar)
        response = self.post(children=[self.ada.pk, self.bola.pk], share_mode="oldest")

        txn = PaymentTransaction.all_objects.get(family=self.family)
        self.assertRedirects(response, txn.get_absolute_url(), fetch_redirect_response=False)
        shares = {p.student: p.amount for p in txn.shares()}
        self.assertEqual(sum(shares.values()), D("70000"))
        self.assertEqual(sorted(shares.values()), [D("20000"), D("50000")])
        self.assertTrue(all(p.status == PaymentStatus.CONFIRMED for p in txn.shares()))
        self.assertEqual(txn.unallocated, D("0"))

    def test_equally_and_a_leftover_stays_unshared(self):
        self.client.force_login(self.bursar)
        self.post(children=[self.ada.pk, self.bola.pk], share_mode="equal", amount="120000")

        txn = PaymentTransaction.all_objects.get(family=self.family)
        self.assertEqual(
            {p.student: p.amount for p in txn.shares()}, {self.ada: D("50000"), self.bola: D("50000")}
        )
        self.assertEqual(txn.unallocated, D("20000"))

    def test_custom_shares(self):
        self.client.force_login(self.bursar)
        self.post(children=[self.ada.pk, self.bola.pk], share_mode="custom",
                  **{f"share_{self.ada.pk}": "45000", f"share_{self.bola.pk}": "25000"})

        txn = PaymentTransaction.all_objects.get(family=self.family)
        self.assertEqual(
            {p.student: p.amount for p in txn.shares()}, {self.ada: D("45000"), self.bola: D("25000")}
        )

    def test_a_bad_custom_split_saves_nothing(self):
        self.client.force_login(self.bursar)
        response = self.post(children=[self.ada.pk], share_mode="custom",
                             **{f"share_{self.ada.pk}": "60000"})

        self.assertEqual(response.status_code, 200)
        self.assertIn("children", response.context["form"].errors)
        self.assertFalse(PaymentTransaction.all_objects.filter(family=self.family).exists())

    def test_pending_stays_pending_with_its_shares(self):
        self.client.force_login(self.bursar)
        self.post(children=[self.ada.pk], share_mode="oldest", confirm_now="", amount="30000")

        txn = PaymentTransaction.all_objects.get(family=self.family)
        self.assertEqual(txn.status, PaymentStatus.PENDING)
        self.assertEqual([p.status for p in txn.shares()], [PaymentStatus.PENDING])

    def test_a_child_from_another_family_cannot_be_ticked(self):
        self.client.force_login(self.bursar)
        response = self.post(children=[self.chidi.pk], share_mode="oldest")

        self.assertEqual(response.status_code, 200)
        self.assertIn("children", response.context["form"].errors)
        self.assertFalse(PaymentTransaction.all_objects.filter(family=self.family).exists())

    def test_nobody_ticked_records_it_unshared_as_before(self):
        self.client.force_login(self.bursar)
        self.post()

        txn = PaymentTransaction.all_objects.get(family=self.family)
        self.assertEqual(list(txn.shares()), [])
        self.assertEqual(txn.unallocated, D("70000"))

    def test_a_refused_share_rolls_the_payment_back(self):
        """If allocate refuses a share the plan allowed, nothing is saved."""
        self.client.force_login(self.bursar)
        original = allocation.allocate

        def refuse(*args, **kwargs):
            raise allocation.AllocationError("Refused for the test.")

        allocation.allocate = refuse
        try:
            response = self.post(children=[self.ada.pk], share_mode="oldest")
        finally:
            allocation.allocate = original

        self.assertContains(response, "Refused for the test.")
        self.assertFalse(PaymentTransaction.all_objects.filter(family=self.family).exists())
        self.assertFalse(Payment.all_objects.filter(student=self.ada).exists())

    def test_pressing_twice_records_once(self):
        self.client.force_login(self.bursar)
        self.post(children=[self.ada.pk], share_mode="oldest")
        self.post(children=[self.ada.pk], share_mode="oldest")

        self.assertEqual(PaymentTransaction.all_objects.filter(family=self.family).count(), 1)
        self.assertEqual(Payment.all_objects.filter(student=self.ada).count(), 1)
