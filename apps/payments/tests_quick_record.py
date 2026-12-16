"""The prototype's school dashboard (screens 9 to 11) and who may record.

Real figures, scoped to the signed-in person's school and campus; amounts checked
on the server; nobody reaches another school's or campus's children.
"""

from __future__ import annotations

from decimal import Decimal

from django.test import Client
from django.urls import reverse


from .tests import PaymentsTestCase

D = Decimal


class RecordScreenAccessTests(PaymentsTestCase):
    """The short record screen became the one record screen (tests_record.py)."""

    url = reverse("payments:record")

    def test_signed_out_is_sent_to_sign_in_and_csrf_is_on(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.bursar)
        response = client.post(self.url, {"children": [self.ada.pk], "amount": "1"})
        self.assertEqual(response.status_code, 403)


class DashboardHeaderTests(PaymentsTestCase):
    def test_real_figures_and_the_owed_list_with_pay_codes(self):
        self.pay(self.ada, "20000")
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("core:bursar_dashboard"))
        html = response.content.decode()
        self.assertIn("You see the whole term", html)
        self.assertIn("First term", html)
        self.assertIn("2025/2026 session", html)
        self.assertIn("Collected", html)
        self.assertNotIn("reconciled", html.lower())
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

    def test_collected_is_collected_over_expected(self):
        self.pay(self.ada, "25000")
        self.client.force_login(self.bursar)
        context = self.client.get(reverse("core:bursar_dashboard")).context
        expected = context["expected_total"]
        self.assertEqual(
            context["collected_percent"], round(D("25000") * 100 / expected, 1),
        )
