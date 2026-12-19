"""The redesigned Reports and Payments pages, and their PDF downloads.

Built on the payments fixtures: two campuses, JSS 1 at North priced at 50,000.
"""

from __future__ import annotations

from decimal import Decimal

from django.urls import reverse

from apps.payments import balances
from apps.payments.models import PaymentMethod, PaymentStatus
from apps.payments.tests import PaymentsTestCase


class ReportPageTests(PaymentsTestCase):
    url = reverse("reports:index")

    def test_the_summary_shows_collected_outstanding_months_and_methods(self):
        self.pay(self.ada, "20000", method=PaymentMethod.TRANSFER)
        self.pay(self.bola, "10000", method=PaymentMethod.CASH)
        self.client.force_login(self.principal)
        response = self.client.get(self.url)

        extras = response.context["report"].extras
        self.assertEqual(extras["collected"], Decimal("30000"))
        with self.as_user(self.principal):
            owed = sum((r.owed for r in balances.outstanding()), Decimal("0"))
        self.assertEqual(extras["outstanding"], owed)
        self.assertEqual(len(extras["months"]), 1)
        self.assertEqual(extras["months"][0]["height"], 100)
        self.assertEqual(
            {m["label"]: m["percent"] for m in extras["methods"]},
            {"Bank transfer": 67, "Cash": 33},
        )
        self.assertContains(response, "Collected by month")
        self.assertContains(response, "How parents paid")

    def test_the_downloads_are_listed_with_the_scope(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.url, {"branch": self.north.pk})

        for name in ("reports:pdf", "reports:debtors_pdf", "reports:ledger_pdf"):
            self.assertContains(response, reverse(name) + f"?branch={self.north.pk}")
        # Fees by class lives under Fees now; Reports neither links to it nor
        # offers its class-by-class download.
        self.assertNotContains(response, reverse("reports:classes_pdf"))
        self.assertNotContains(response, "Fee collection by class")

    def test_the_briefing_says_it_in_sentences(self):
        self.pay(self.ada, "20000")
        self.pay(self.bola, "5000", status=PaymentStatus.PENDING)
        self.client.force_login(self.owner)
        response = self.client.get(self.url)
        lines = response.context["report"].extras["briefing"]
        self.assertTrue(lines[0].startswith("Today, 1 payment came in"), lines)
        self.assertTrue(any("still owed" in line for line in lines), lines)
        self.assertTrue(any("furthest behind" in line for line in lines), lines)
        self.assertTrue(any("1 payment (₦5,000) is waiting to be checked." == line for line in lines), lines)
        self.assertContains(response, "Briefing")


class ReportDownloadTests(PaymentsTestCase):
    def get(self, name, user, **params):
        self.client.force_login(user)
        return self.client.get(reverse(name), params)

    def assertPdf(self, response, part):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn("attachment;", response["Content-Disposition"])
        self.assertIn(f"-{part}-", response["Content-Disposition"])
        self.assertTrue(response.content.startswith(b"%PDF"))

    def test_each_download_is_a_pdf_a_bursar_may_have(self):
        self.pay(self.ada, "20000")
        for name, part in (("reports:debtors_pdf", "debtors"),
                           ("reports:ledger_pdf", "payments-ledger"),
                           ("reports:classes_pdf", "classes")):
            with self.subTest(name=name):
                self.assertPdf(self.get(name, self.bursar), part)

    def test_the_term_summary_keeps_its_filename(self):
        response = self.get("reports:pdf", self.bursar)
        self.assertIn("-collections-", response["Content-Disposition"])

    def test_the_debtors_list_names_who_owes_at_this_campus_only(self):
        self.pay(self.ada, "50000")
        with self.as_user(self.bursar):
            from apps.reports import reporting

            report = reporting.debtors(reporting.resolve_scope())
        names = [
            row[0].text for table in report.tables for row in table.rows
        ]
        self.assertIn(self.bola.formal_name, names)
        self.assertNotIn(self.ada.formal_name, names)          # paid up
        self.assertNotIn(self.south_kid.formal_name, names)    # another campus
        self.assertEqual(report.stats[0].value.text, "2")       # Bola and Chidi

    def test_the_ledger_counts_only_confirmed_money(self):
        self.pay(self.ada, "20000")
        self.pay(self.bola, "5000", status=PaymentStatus.PENDING)
        with self.as_user(self.bursar):
            from apps.payments.models import Payment
            from apps.reports import reporting

            report = reporting.payments_ledger(
                list(Payment.objects.all()), scope_label="North", period_label="Term"
            )
        table = report.tables[0]
        self.assertEqual(len(table.rows), 2)
        self.assertEqual(table.total[7].plain, report.stats[1].value.plain)
        self.assertIn("20,000", report.stats[1].value.plain)
        self.assertIn("5,000", report.stats[2].value.plain)

    def test_signed_out_cannot_download(self):
        response = self.client.get(reverse("reports:debtors_pdf"))
        self.assertEqual(response.status_code, 302)


class PaymentsPageTests(PaymentsTestCase):
    url = reverse("payments:index")

    def test_it_shows_this_term_with_outstanding_by_default(self):
        self.pay(self.ada, "20000")
        self.client.force_login(self.bursar)
        response = self.client.get(self.url)

        self.assertEqual(response.context["chosen_term"], "current")
        with self.as_user(self.bursar):
            owed = sum((r.owed for r in balances.outstanding()), Decimal("0"))
        self.assertEqual(response.context["outstanding_total"], owed)
        self.assertContains(response, "Analysis")
        self.assertContains(response, reverse("payments:ledger_pdf"))

    def test_the_class_filter(self):
        self.pay(self.ada, "20000")
        self.pay(self.dami, "1000")
        self.client.force_login(self.bursar)
        response = self.client.get(self.url, {"school_class": self.jss1.pk})

        self.assertEqual([p.student for p in response.context["payments"]], [self.ada])
        self.assertTrue(response.context["is_filtered"])

    def test_all_terms_shows_older_payments_and_no_outstanding(self):
        from apps.fees.models import Term, TermSequence

        old = Term.all_objects.create(
            branch=self.north, name="Third Term 2024/2025", academic_year="2024/2025",
            sequence=TermSequence.THIRD,
        )
        earlier = self.pay(self.ada, "3000", term=old)
        self.pay(self.bola, "2000")
        self.client.force_login(self.bursar)

        this_term = self.client.get(self.url)
        self.assertNotIn(earlier, list(this_term.context["payments"]))
        every = self.client.get(self.url, {"term": "all"})
        self.assertIn(earlier, list(every.context["payments"]))
        self.assertNotIn("outstanding_total", every.context)
        one = self.client.get(self.url, {"term": old.pk})
        self.assertEqual(list(one.context["payments"]), [earlier])

    def test_the_download_follows_the_filters(self):
        self.pay(self.ada, "20000")
        self.pay(self.dami, "1000")
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("payments:ledger_pdf"), {"school_class": self.jss1.pk})

        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn("-payments-ledger-", response["Content-Disposition"])
