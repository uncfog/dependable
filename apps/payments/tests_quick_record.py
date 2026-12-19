"""The prototype's school dashboard (screens 9 to 11) and who may record.

Real figures, scoped to the signed-in person's school and campus; amounts checked
on the server; nobody reaches another school's or campus's children.
"""

from __future__ import annotations

from decimal import Decimal

from django.test import Client
from django.urls import reverse


from apps.payments.models import PaymentSource, PaymentStatus

from .tests import FIFTY_K, PaymentsTestCase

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
    def test_real_figures_and_who_still_owes_without_pay_codes(self):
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
        # The review: no pay codes on the home screen.
        self.assertNotIn("pay_code", rows[0])
        self.assertNotIn("CD-", html)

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


class HomeTaskTests(PaymentsTestCase):
    """The review's home: task cards, Who still owes, and the owner's week."""

    def home(self, user, name="core:bursar_dashboard", **params):
        self.client.force_login(user)
        return self.client.get(reverse(name), params)

    def test_payments_to_check_and_parent_reports_are_separate_cards(self):
        self.pay(self.ada, "1000", status=PaymentStatus.PENDING)
        self.pay(self.bola, "2500", status=PaymentStatus.PENDING, source=PaymentSource.PARENT)
        tasks = self.home(self.bursar).context["tasks"]
        self.assertEqual([t["title"] for t in tasks],
                         ["1 payment to check", "1 parent report waiting"])
        self.assertEqual([t["amount"] for t in tasks], [D("1000"), D("2500")])
        self.assertTrue(tasks[0]["href"].endswith("?from=school"))
        self.assertTrue(tasks[1]["href"].endswith("?from=parents"))

    def test_the_queue_narrows_to_what_the_card_said(self):
        mine = self.pay(self.ada, "1000", status=PaymentStatus.PENDING)
        report = self.pay(self.bola, "2500", status=PaymentStatus.PENDING,
                          source=PaymentSource.PARENT)
        self.client.force_login(self.bursar)
        url = reverse("payments:pending")
        self.assertEqual(list(self.client.get(url, {"from": "parents"}).context["payments"]), [report])
        self.assertEqual(list(self.client.get(url, {"from": "school"}).context["payments"]), [mine])

    def test_nothing_waiting_shows_no_cards(self):
        self.assertEqual(self.home(self.bursar).context["tasks"], [])

    def test_owing_paid_and_all_with_their_counts(self):
        self.pay(self.ada, FIFTY_K)
        context = self.home(self.bursar).context
        counts = context["who_counts"]
        self.assertEqual(counts["paid"], 1)
        self.assertGreaterEqual(counts["all"], counts["owing"] + counts["paid"])
        paid = self.home(self.bursar, who="paid").context
        self.assertEqual([r["student"] for r in paid["owed_rows"]], [self.ada])
        self.assertIn("balance=paid", paid["who_see_all"])

    def test_the_search_narrows_the_list(self):
        context = self.home(self.bursar, who_q="Bola").context
        self.assertEqual([r["student"] for r in context["owed_rows"]], [self.bola])
        self.assertIn("q=Bola", context["who_see_all"])

    def test_the_owner_reads_what_waits_and_recent_activity(self):
        self.pay(self.ada, "4000")
        self.pay(self.bola, "1000", status=PaymentStatus.PENDING)
        context = self.home(self.owner, "core:school_dashboard").context
        self.assertTrue(context["owner_home"])
        self.assertEqual(context["waiting_total"], D("1000"))
        self.assertNotIn("week_total", context)
        self.assertNotContains(self.home(self.owner, "core:school_dashboard"), "This week")
        # An owner who records nothing gets no task cards.
        self.assertEqual(context["tasks"], [])

    def test_an_owner_who_records_payments_gets_the_cards(self):
        self.pay(self.ada, "1000", status=PaymentStatus.PENDING, recorded_by=self.owner)
        context = self.home(self.owner, "core:school_dashboard").context
        self.assertEqual(len(context["tasks"]), 1)

    def test_charge_on_pos_is_not_offered_until_it_exists(self):
        response = self.home(self.bursar)
        self.assertNotContains(response, "Charge on POS")
