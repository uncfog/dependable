"""Quick payment: one child, one amount, saved, and straight on to the next."""

from __future__ import annotations

from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from apps.students import fees
from apps.students.models import Student, StudentStatus

from .forms import parse_naira
from .models import Payment, PaymentStatus
from .tests_allocation import build_school

D = Decimal


class QuickTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        for key, value in build_school().items():
            setattr(cls, key, value)

    def setUp(self):
        self.client.force_login(self.bursar)

    def owed(self, student):
        return fees.position_for(Student.all_objects.get(pk=student.pk)).total_owed

    def save(self, student=None, amount="20,000", method="cash", **extra):
        data = {"student": (student or self.ada).pk, "amount": amount, "method": method}
        data.update(extra)
        return self.client.post(reverse("payments:quick"), data)


class RecordingTests(QuickTestCase):
    def test_saves_a_confirmed_payment_and_comes_back_for_the_next(self):
        response = self.save(amount="₦20,000")

        payment = Payment.all_objects.get(student=self.ada)
        self.assertEqual(payment.amount, D("20000"))
        self.assertEqual(payment.status, PaymentStatus.CONFIRMED)
        self.assertEqual(payment.method, "cash")
        self.assertEqual(payment.term, self.n_term)
        self.assertEqual(payment.recorded_by, self.bursar)
        self.assertEqual(payment.transaction.amount, D("20000"))
        self.assertRedirects(response, f"{reverse('payments:quick')}?done={payment.pk}")
        self.assertEqual(self.owed(self.ada), D("30000"))

    def test_the_next_screen_says_what_happened_and_counts_it(self):
        response = self.client.get(self.save().url)

        self.assertContains(response, "₦20,000 recorded for Ada")
        self.assertContains(response, "Ada now owes ₦30,000.")
        self.assertContains(response, "1 today")
        payment = Payment.all_objects.get(student=self.ada)
        self.assertContains(response, reverse("payments:receipt", args=[payment.pk]))

    def test_a_double_tap_records_the_money_once(self):
        self.save()
        self.save()

        self.assertEqual(Payment.all_objects.filter(student=self.ada).count(), 1)

    def test_paying_exactly_what_is_owed_needs_no_extra_step(self):
        self.save(amount="50000")

        self.assertEqual(self.owed(self.ada), D("0"))


class OverpaymentTests(QuickTestCase):
    def test_more_than_owed_is_refused_without_the_credit_box(self):
        response = self.save(amount="60000")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "more than Ada owes")
        self.assertFalse(Payment.all_objects.filter(student=self.ada).exists())

    def test_more_than_owed_is_kept_as_credit_when_ticked(self):
        self.save(amount="60000", keep_as_credit="on")

        position = fees.position_for(Student.all_objects.get(pk=self.ada.pk))
        self.assertEqual(position.total_owed, D("0"))
        self.assertEqual(position.credit, D("10000"))


class RefusalTests(QuickTestCase):
    def test_nothing_or_nonsense_is_refused(self):
        for amount in ("", "0", "abc", "12.345", "-5"):
            with self.subTest(amount=amount):
                response = self.save(amount=amount)
                self.assertEqual(response.status_code, 200)
        self.assertFalse(Payment.all_objects.exists())

    def test_other_and_made_up_methods_are_refused(self):
        for method in ("other", "bitcoin"):
            with self.subTest(method=method):
                self.save(method=method)
        self.assertFalse(Payment.all_objects.exists())

    def test_a_child_at_another_campus_cannot_be_paid_for(self):
        response = self.save(student=self.sade)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Payment.all_objects.filter(student=self.sade).exists())

    def test_a_withdrawn_child_cannot_be_paid_for_here(self):
        Student.all_objects.filter(pk=self.bola.pk).update(status=StudentStatus.WITHDRAWN)

        self.save(student=self.bola)

        self.assertFalse(Payment.all_objects.filter(student=self.bola).exists())

    def test_a_role_that_cannot_record_is_turned_away(self):
        self.client.logout()
        response = self.client.get(reverse("payments:quick"))
        self.assertNotEqual(response.status_code, 200)


class ScreenTests(QuickTestCase):
    def test_choosing_a_child_fills_in_what_they_owe(self):
        response = self.client.get(reverse("payments:quick"), {"student": self.ada.pk})

        self.assertContains(response, 'value="50,000"')
        self.assertContains(response, "Ada Obi")
        self.assertContains(response, "A1")

    def test_a_child_from_another_campus_is_not_shown(self):
        response = self.client.get(reverse("payments:quick"), {"student": self.sade.pk})

        self.assertNotContains(response, "Sade")

    def test_searching_without_scripting_lists_children_and_balances(self):
        response = self.client.get(reverse("payments:quick"), {"q": "ada"})

        self.assertContains(response, "Ada Obi")
        self.assertContains(response, "₦50,000")

    def test_recent_lists_who_this_person_paid_for_today(self):
        self.save(student=self.bola)

        response = self.client.get(reverse("payments:quick"))

        self.assertContains(response, "Recent")
        self.assertContains(response, "Bola Obi")

    def test_someone_elses_payment_is_not_announced(self):
        self.client.force_login(self.principal)
        payment = Payment.all_objects.get(pk=self.client.post(
            reverse("payments:quick"),
            {"student": self.ada.pk, "amount": "1000", "method": "cash"},
        ).url.split("=")[1])
        self.client.force_login(self.bursar)

        response = self.client.get(reverse("payments:quick"), {"done": payment.pk})

        self.assertNotContains(response, "recorded for Ada")


class SearchTests(QuickTestCase):
    def search(self, q):
        return self.client.get(reverse("payments:quick_search"), {"q": q}).json()["results"]

    def test_finds_by_name_with_what_each_owes(self):
        results = self.search("ada")

        self.assertEqual([r["name"] for r in results], ["Ada Obi"])
        # As a number: Postgres sends "50000.00", SQLite "50000".
        self.assertEqual(D(results[0]["owed"]), D("50000"))
        self.assertEqual(results[0]["owed_text"], "₦50,000")

    def test_finds_by_admission_number(self):
        self.assertEqual([r["name"] for r in self.search("A2")], ["Bola Obi"])

    def test_never_reaches_another_campus(self):
        self.assertEqual(self.search("sade"), [])

    def test_one_letter_finds_nobody(self):
        self.assertEqual(self.search("a"), [])

    def test_a_paid_up_child_says_so(self):
        self.save(amount="50000")

        self.assertEqual(self.search("ada")[0]["owed_text"], "Paid up")


class ParseNairaTests(TestCase):
    def test_reads_what_a_bursar_types(self):
        self.assertEqual(parse_naira("₦45,000"), D("45000"))
        self.assertEqual(parse_naira(" 1,250.50 "), D("1250.50"))
        self.assertIsNone(parse_naira("12.345"))
        self.assertIsNone(parse_naira("NaN"))
        self.assertIsNone(parse_naira("1e5"))
