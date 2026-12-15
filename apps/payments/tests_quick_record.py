"""The prototype's school dashboard and short "Record a payment" (screens 9 to 11).

Real figures, scoped to the signed-in person's school and campus; amounts checked
on the server; nobody reaches another school's or campus's children.
"""

from __future__ import annotations

from decimal import Decimal

from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.core.roles import Role
from apps.payments.models import Payment, PaymentMethod, PaymentStatus
from apps.schools.models import Branch, School

from .tests import PaymentsTestCase

D = Decimal


class QuickRecordTests(PaymentsTestCase):
    url = reverse("payments:quick")

    def test_the_form_lists_only_children_in_scope(self):
        self.client.force_login(self.bursar)
        response = self.client.get(self.url)
        self.assertContains(response, "Transfers start arriving. Check each one, then record it")
        students = {row.student for row in response.context["rows"]}
        self.assertIn(self.ada, students)
        self.assertNotIn(self.south_kid, students)

    def test_recording_confirms_a_transfer_and_shows_the_receipt(self):
        self.client.force_login(self.bursar)
        response = self.client.post(self.url, {"student": self.ada.pk, "amount": "20,000"})
        payment = Payment.objects.get(student=self.ada)
        self.assertRedirects(response, reverse("payments:recorded", args=[payment.pk]))
        self.assertEqual(
            (payment.amount, payment.status, payment.method),
            (D("20000"), PaymentStatus.CONFIRMED, PaymentMethod.TRANSFER),
        )
        self.assertEqual(payment.term, self.term)
        page = self.client.get(response.url)
        self.assertContains(page, "Checked, then receipted")
        self.assertContains(page, "₦30,000")  # 50,000 less 20,000
        self.assertContains(page, reverse("payments:receipt", args=[payment.pk]))
        # The printable receipt carries the child's pay code.
        from apps.parents.services import pay_code_for

        receipt = self.client.get(reverse("payments:receipt", args=[payment.pk]))
        self.assertContains(receipt, pay_code_for(self.ada))

    def test_paying_in_full_says_so(self):
        self.client.force_login(self.bursar)
        response = self.client.post(self.url, {"student": self.ada.pk, "amount": "50000"})
        page = self.client.get(response.url).content.decode()
        self.assertIn("Fully paid", page)
        self.assertIn("first term fees are paid", page)

    def test_amounts_are_checked_on_the_server(self):
        self.client.force_login(self.bursar)
        for amount in ("0", "", "-100", "abc", "50001"):
            with self.subTest(amount=amount):
                response = self.client.post(self.url, {"student": self.ada.pk, "amount": amount})
                self.assertEqual(response.status_code, 400)
                self.assertContains(response, "Enter an amount between ₦1 and ₦50,000.", status_code=400)
        self.assertFalse(Payment.objects.filter(student=self.ada).exists())

    def test_nothing_owed_is_refused(self):
        self.pay(self.ada, "50000")
        self.client.force_login(self.bursar)
        response = self.client.post(self.url, {"student": self.ada.pk, "amount": "1"})
        self.assertContains(response, "Nothing is owed for this student.", status_code=400)

    def test_another_campus_child_cannot_be_recorded(self):
        self.client.force_login(self.bursar)
        response = self.client.post(self.url, {"student": self.south_kid.pk, "amount": "100"})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Payment.all_objects.filter(student=self.south_kid).exists())

    def test_another_schools_staff_get_nothing(self):
        other = School.all_objects.create(name="Elsewhere")
        branch = Branch.all_objects.create(school=other, name="Main")
        outsider = User.objects.create_user(
            "else.bursar", password="pw", role=Role.BURSAR, school=other, branch=branch,
        )
        self.client.force_login(outsider)
        response = self.client.post(self.url, {"student": self.ada.pk, "amount": "100"})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Payment.all_objects.filter(student=self.ada).exists())
        # Nor another school's receipt page.
        self.client.force_login(self.bursar)
        self.client.post(self.url, {"student": self.ada.pk, "amount": "100"})
        payment = Payment.objects.get(student=self.ada)
        self.client.force_login(outsider)
        self.assertEqual(
            self.client.get(reverse("payments:recorded", args=[payment.pk])).status_code, 404,
        )

    def test_signed_out_is_sent_to_sign_in_and_csrf_is_on(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.bursar)
        self.assertEqual(client.post(self.url, {"student": self.ada.pk, "amount": "1"}).status_code, 403)

    def test_the_platform_owner_cannot_record(self):
        platform = User.objects.create_user("plat", password="pw", role=Role.PLATFORM_OWNER)
        self.client.force_login(platform)
        self.assertEqual(self.client.get(self.url).status_code, 403)


class DashboardHeaderTests(PaymentsTestCase):
    def test_real_figures_and_the_owed_list_with_pay_codes(self):
        self.pay(self.ada, "20000")
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("core:bursar_dashboard"))
        html = response.content.decode()
        self.assertIn("You see the whole term", html)
        self.assertIn("First term", html)
        self.assertIn("2025/2026 session", html)
        self.assertIn("Fee reconciled", html)
        rows = response.context["owed_rows"]
        # Most owed first; Ada, who paid 20,000, is last of the JSS 1 children.
        self.assertEqual(rows[-1]["student"], self.ada)
        self.assertEqual(rows[-1]["owed"], D("30000"))
        self.assertTrue(all(row["pay_code"].startswith("CD-") for row in rows))
        self.assertIn(rows[0]["pay_code"], html)

    def test_the_list_is_scoped_to_the_campus(self):
        self.client.force_login(self.bursar)
        rows = self.client.get(reverse("core:bursar_dashboard")).context["owed_rows"]
        self.assertNotIn(self.south_kid, [row["student"] for row in rows])
        self.client.force_login(self.south_bursar)
        rows = self.client.get(reverse("core:bursar_dashboard")).context["owed_rows"]
        self.assertEqual({row["student"] for row in rows}, {self.south_kid})

    def test_the_owner_sees_every_campus(self):
        self.client.force_login(self.owner)
        rows = self.client.get(reverse("core:school_dashboard")).context["owed_rows"]
        self.assertIn(self.south_kid, [row["student"] for row in rows])

    def test_reconciled_is_collected_over_expected(self):
        self.pay(self.ada, "25000")
        self.client.force_login(self.bursar)
        context = self.client.get(reverse("core:bursar_dashboard")).context
        expected = context["expected_total"]
        self.assertEqual(
            context["reconciled_percent"], round(D("25000") * 100 / expected, 1),
        )
