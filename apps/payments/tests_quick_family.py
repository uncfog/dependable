"""Quick payment's Family tab: one sum from a parent, shared, and on to the next."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.schools.models import SchoolModule
from apps.students import fees
from apps.students.models import Student

from .models import Payment, PaymentStatus, PaymentTransaction, TransactionKind
from .quick_family import suggested_split
from .tests_allocation import build_school

D = Decimal


class FamilyTabTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        for key, value in build_school().items():
            setattr(cls, key, value)
        SchoolModule.set_state(cls.school, "families", True)

    def setUp(self):
        self.client.force_login(self.bursar)

    def owed(self, student):
        return fees.position_for(Student.all_objects.get(pk=student.pk)).total_owed

    def save(self, total="100,000", shares=None, method="transfer", **extra):
        data = {"family": self.family.pk, "total": total, "method": method}
        for student, amount in (shares or {}).items():
            data[f"share_{student.pk}"] = amount
        data.update(extra)
        return self.client.post(reverse("payments:quick_family"), data)

    def family_payments(self):
        return PaymentTransaction.all_objects.filter(kind=TransactionKind.FAMILY)


class RecordingTests(FamilyTabTestCase):
    def test_one_sum_is_received_and_shared_between_the_children(self):
        response = self.save(total="₦100,000", shares={self.ada: "50,000", self.bola: "50000"})

        txn = self.family_payments().get()
        self.assertEqual(txn.amount, D("100000"))
        self.assertEqual(txn.status, PaymentStatus.CONFIRMED)
        self.assertEqual(txn.family, self.family)
        self.assertEqual(txn.branch, self.north)
        self.assertEqual(txn.date_paid, timezone.localdate())
        self.assertEqual(txn.unallocated, D("0"))
        self.assertEqual(self.owed(self.ada), D("0"))
        self.assertEqual(self.owed(self.bola), D("0"))
        self.assertEqual(self.owed(self.chidi), D("50000"))
        self.assertRedirects(response, f"{reverse('payments:quick_family')}?done={txn.pk}")

    def test_money_not_given_to_a_child_is_kept_unallocated_and_shown(self):
        response = self.client.get(
            self.save(total="120000", shares={self.ada: "50000", self.bola: "50000"}).url
        )

        txn = self.family_payments().get()
        self.assertEqual(txn.unallocated, D("20000"))
        self.assertContains(response, "₦120,000 recorded from The Obis")
        self.assertContains(response, "₦20,000 is not shared yet.")
        self.assertContains(response, txn.get_absolute_url())

    def test_each_child_reached_counts_toward_today(self):
        response = self.client.get(
            self.save(total="60000", shares={self.ada: "30000", self.bola: "30000"}).url
        )

        self.assertContains(response, "2 today")
        self.assertContains(response, "Shared between 2 children.")

    def test_a_double_tap_records_the_money_once(self):
        self.save(shares={self.ada: "50000"})
        self.save(shares={self.ada: "50000"})

        self.assertEqual(self.family_payments().count(), 1)
        self.assertEqual(Payment.all_objects.filter(student=self.ada).count(), 1)


class RefusalTests(FamilyTabTestCase):
    def test_sharing_more_than_was_received_is_refused(self):
        response = self.save(total="50000", shares={self.ada: "30000", self.bola: "30000"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "more is shared out than was received")
        self.assertFalse(self.family_payments().exists())

    def test_paying_a_child_more_than_they_owe_needs_the_credit_box(self):
        response = self.save(total="60000", shares={self.ada: "60000"})

        self.assertContains(response, "Ada would be paid more than they owe")
        self.assertFalse(self.family_payments().exists())

    def test_with_the_credit_box_the_extra_is_the_childs_credit(self):
        self.save(total="60000", shares={self.ada: "60000"}, allow_credit="on")

        position = fees.position_for(Student.all_objects.get(pk=self.ada.pk))
        self.assertEqual(position.credit, D("10000"))

    def test_a_refused_share_leaves_nothing_behind(self):
        # Money already waiting for Ada counts against what she owes, which the
        # allocation rules catch after the form has passed. Nothing may be kept.
        Payment.all_objects.create(
            branch=self.north, student=self.ada, term=self.n_term, amount=D("10000"),
            status=PaymentStatus.PENDING,
        )
        before = PaymentTransaction.all_objects.count()

        response = self.save(total="50000", shares={self.ada: "50000"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ada Obi:")
        self.assertEqual(PaymentTransaction.all_objects.count(), before)

    def test_a_child_at_another_campus_gets_nothing_from_here(self):
        self.save(total="50000", shares={self.sade: "50000"})

        self.assertFalse(Payment.all_objects.filter(student=self.sade).exists())
        self.assertEqual(self.family_payments().get().unallocated, D("50000"))

    def test_nonsense_amounts_are_refused(self):
        for total in ("", "0", "abc", "1e5"):
            with self.subTest(total=total):
                self.assertEqual(self.save(total=total).status_code, 200)
        self.assertFalse(self.family_payments().exists())

    def test_other_methods_are_refused(self):
        self.save(method="other", shares={self.ada: "50000"})

        self.assertFalse(self.family_payments().exists())


class ScreenTests(FamilyTabTestCase):
    def test_choosing_a_family_fills_in_the_total_and_the_split(self):
        response = self.client.get(reverse("payments:quick_family"), {"family": self.family.pk})

        self.assertContains(response, 'value="150,000"')
        for child in (self.ada, self.bola, self.chidi):
            self.assertContains(response, f'name="share_{child.pk}" value="50,000"')
        self.assertNotContains(response, "Sade")
        self.assertContains(response, "children at another campus")

    def test_the_school_owner_sees_every_campus(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("payments:quick_family"), {"family": self.family.pk})

        self.assertContains(response, f'name="share_{self.sade.pk}"')

    def test_searching_by_a_childs_name_finds_the_family(self):
        response = self.client.get(reverse("payments:quick_family_search"), {"q": "chidi"})

        results = response.json()["results"]
        self.assertEqual([r["name"] for r in results], ["The Obis"])
        names = [c["name"] for c in results[0]["children"]]
        self.assertNotIn("Sade Obi", names)
        self.assertTrue(results[0]["elsewhere"])
        # As a number: Postgres sends "150000.00", SQLite "150000".
        self.assertEqual(D(results[0]["owed"]), D("150000"))

    def test_searching_without_scripting_lists_families(self):
        response = self.client.get(reverse("payments:quick_family"), {"q": "obi"})

        self.assertContains(response, "The Obis")
        self.assertContains(response, "₦150,000")

    def test_the_one_student_tab_offers_the_family_tab(self):
        response = self.client.get(reverse("payments:quick"))

        self.assertContains(response, reverse("payments:quick_family"))


class SwitchedOffTests(FamilyTabTestCase):
    def setUp(self):
        super().setUp()
        SchoolModule.set_state(self.school, "families", False)

    def test_no_family_tab_without_families(self):
        response = self.client.get(reverse("payments:quick"))

        self.assertNotContains(response, reverse("payments:quick_family"))
        self.assertEqual(
            self.client.get(reverse("payments:quick_family")).status_code, 403
        )
        self.assertEqual(
            self.client.get(reverse("payments:quick_family_search"), {"q": "obi"}).status_code,
            403,
        )


class SuggestedSplitTests(TestCase):
    @staticmethod
    def row(pk, arrears, outstanding):
        return SimpleNamespace(
            student=SimpleNamespace(pk=pk),
            position=SimpleNamespace(
                arrears_outstanding=D(arrears), outstanding=D(outstanding)
            ),
        )

    def test_earlier_terms_first_then_this_term_in_order(self):
        rows = [self.row(1, "0", "30000"), self.row(2, "20000", "40000")]

        self.assertEqual(suggested_split(D("30000"), rows), {1: D("10000"), 2: D("20000")})
        self.assertEqual(suggested_split(D("60000"), rows), {1: D("30000"), 2: D("30000")})

    def test_never_more_than_owed(self):
        rows = [self.row(1, "0", "10000")]

        self.assertEqual(suggested_split(D("50000"), rows), {1: D("10000")})
