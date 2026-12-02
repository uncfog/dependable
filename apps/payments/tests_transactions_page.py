"""The Payments page lists transactions: one child's payment or a whole family's."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from django.urls import reverse

from apps.families.models import Family, FamilyMembership
from apps.schools.models import SchoolModule

from . import allocation
from .models import PaymentStatus, PaymentTransaction
from .tests import PaymentsTestCase

D = Decimal


class TransactionsPageTests(PaymentsTestCase):
    url = reverse("payments:index")

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        SchoolModule.all_objects.create(school=cls.alpha, key="families", enabled=True)
        cls.family = Family.all_objects.create(school=cls.alpha, name="Obi family")
        for kid in (cls.ada, cls.bola):
            FamilyMembership.all_objects.create(branch=cls.north, family=cls.family, student=kid)

    def receive(self, amount="90000", status=PaymentStatus.CONFIRMED):
        with self.as_user(self.bursar):
            return allocation.receive(
                family=self.family, amount=D(amount), actor=self.bursar,
                branch=self.north, date_paid=date(2026, 1, 5),
                method="transfer", status=status,
            )

    def share(self, txn, kid, amount):
        with self.as_user(self.bursar):
            allocation.allocate(txn, kid, D(amount), actor=self.bursar)

    def rows(self, **params):
        self.client.force_login(self.bursar)
        response = self.client.get(self.url, params)
        return response, response.context["rows"]

    def test_a_family_payment_is_one_row_naming_its_children(self):
        txn = self.receive()
        self.share(txn, self.ada, "50000")
        self.share(txn, self.bola, "40000")
        self.pay(self.chidi, "20000")

        response, rows = self.rows()
        self.assertEqual(len(rows), 2)
        family_row = next(r for r in rows if r.txn == txn)
        self.assertEqual(family_row.title, "Obi family · 2 children")
        self.assertEqual(family_row.href, txn.get_absolute_url())
        self.assertContains(response, "Obi family · 2 children")
        self.assertContains(response, "+₦90,000")

    def test_one_childs_payment_reads_as_that_child(self):
        payment = self.pay(self.ada, "20000")
        _, rows = self.rows()
        self.assertEqual(rows[0].payment, payment)
        self.assertEqual(rows[0].href, payment.get_absolute_url())
        self.assertIn(payment.receipt_number, rows[0].number)

    def test_unshared_family_money_is_listed_and_counted(self):
        txn = self.receive("150000")
        response, rows = self.rows()
        self.assertEqual([r.txn for r in rows], [txn])
        self.assertEqual(rows[0].unshared, D("150000"))
        self.assertEqual(response.context["confirmed_total"], D("150000"))
        self.assertContains(response, "not yet shared")

    def test_a_partly_shared_payment_counts_once(self):
        txn = self.receive("90000")
        self.share(txn, self.ada, "50000")
        response, _ = self.rows()
        self.assertEqual(response.context["confirmed_total"], D("90000"))

    def test_a_class_filter_keeps_shared_rows_and_drops_unshared_money(self):
        shared = self.receive("50000")
        self.share(shared, self.ada, "50000")
        self.receive("30000")  # nobody's yet

        response, rows = self.rows(school_class=self.jss1.pk)
        self.assertEqual([r.txn for r in rows], [shared])
        self.assertEqual(response.context["confirmed_total"], D("50000"))

    def test_the_status_filter_works_on_family_payments(self):
        pending = self.receive("10000", status=PaymentStatus.PENDING)
        self.receive("20000")
        response, rows = self.rows(status="pending")
        self.assertEqual([r.txn for r in rows], [pending])
        self.assertEqual(response.context["pending_count"], 1)

    def test_search_finds_a_family_by_name(self):
        txn = self.receive()
        self.pay(self.chidi, "20000")
        _, rows = self.rows(q="Obi fam")
        self.assertEqual([r.txn for r in rows], [txn])

    def test_an_earlier_term_leaves_out_unshared_money(self):
        from apps.fees.models import Term, TermSequence

        old = Term.all_objects.create(
            branch=self.north, name="Third Term 2024/2025", academic_year="2024/2025",
            sequence=TermSequence.THIRD,
        )
        self.receive()
        _, rows = self.rows(term=old.pk)
        self.assertEqual(rows, [])

    def test_no_status_chips_and_no_family_payment_links(self):
        self.receive()
        response, _ = self.rows()
        self.assertNotContains(response, "payments-chips")
        self.assertNotContains(response, ">Family payment<")
        self.assertNotContains(response, f'href="{reverse("payments:shared_list")}?show=all"')
        self.assertNotContains(response, f'href="{reverse("payments:shared_record")}"')

    def test_another_campus_family_money_is_not_listed(self):
        self.receive()
        self.client.force_login(self.south_bursar)
        response = self.client.get(self.url)
        self.assertEqual(response.context["rows"], [])
        self.assertEqual(PaymentTransaction.all_objects.count(), 1)
