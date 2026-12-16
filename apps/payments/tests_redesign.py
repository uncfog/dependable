"""The screens the navy-and-mint redesign added.

Fees by class, Me, All
services and the phone home's tiles. Built on the payments fixtures: two campuses
of one school, with JSS 1 at North priced at 50,000 a term.
"""

from __future__ import annotations

from decimal import Decimal

from django.urls import reverse

from apps.payments.models import PaymentStatus
from apps.reports import reporting

from .tests import PaymentsTestCase


class ClassCollectionTests(PaymentsTestCase):
    url = reverse("reports:by_class")

    def test_matches_the_reports_own_class_figures(self):
        self.pay(self.ada, "50000")
        self.pay(self.bola, "10000")
        self.client.force_login(self.principal)
        response = self.client.get(self.url)

        rows = {row["label"]: row for row in response.context["rows"]}
        jss1 = next(row for label, row in rows.items() if label.startswith("JSS 1"))
        self.assertEqual(jss1["expected"], Decimal("150000"))
        self.assertEqual(jss1["collected"], Decimal("60000"))
        self.assertEqual(jss1["percent"], 40)
        self.assertEqual(jss1["owing"], 2)
        self.assertEqual(jss1["tone"], "overdue")

        # The same groups the collections report puts in its class table.
        with self.as_user(self.principal):
            report = reporting.build(reporting.resolve_scope())
        by_class = next(table for table in report.tables if table.title == "By class")
        self.assertEqual(
            len(by_class.rows), len([row for row in rows.values() if row["priced"]])
        )

    def test_lowest_first_then_class_order(self):
        self.pay(self.ada, "50000")
        self.pay(self.bola, "50000")
        self.pay(self.chidi, "50000")
        self.client.force_login(self.principal)

        lowest = self.client.get(self.url).context["rows"]
        percents = [row["percent"] for row in lowest]
        self.assertEqual(percents, sorted(percents))

        in_order = self.client.get(self.url, {"sort": "class"})
        self.assertEqual(in_order.context["sort"], "class")
        self.assertContains(in_order, 'aria-current="true">Class order')

    def test_a_class_with_no_fees_says_so(self):
        self.client.force_login(self.principal)
        response = self.client.get(self.url)

        self.assertContains(response, "No fee structure for this class yet")

    def test_tones_follow_the_share_collected(self):
        self.pay(self.ada, "50000")
        self.pay(self.bola, "50000")
        self.pay(self.chidi, "25000")
        self.client.force_login(self.principal)
        rows = self.client.get(self.url).context["rows"]
        jss1 = next(row for row in rows if row["label"].startswith("JSS 1"))

        self.assertEqual(jss1["percent"], 83)
        self.assertEqual(jss1["tone"], "paid")

    def test_another_campus_is_not_counted(self):
        self.client.force_login(self.bursar)
        labels = [row["sublabel"] for row in self.client.get(self.url).context["rows"]]

        self.assertTrue(all(label == "" for label in labels))
        self.assertEqual(len(labels), 2)

    def test_no_current_term_is_explained(self):
        self.term.is_current = False
        self.term.save()
        self.client.force_login(self.principal)

        self.assertContains(self.client.get(self.url), "No current term is set")


class MeAndServicesTests(PaymentsTestCase):
    def test_me_names_the_account_and_its_settings(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("core:me"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "School settings")
        self.assertContains(response, "Account settings")
        self.assertContains(response, reverse("core:services"))
        self.assertContains(response, "Log out")

    def test_me_leaves_out_what_the_role_does_not_get(self):
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("core:me"))

        self.assertNotContains(response, "School settings")
        self.assertNotContains(response, f'href="{reverse("core:school_settings")}"')

    def test_all_services_is_the_sidebar_as_tiles(self):
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("core:services"))

        hrefs = {
            tile["href"] for group in response.context["groups"] for tile in group["tiles"]
        }
        self.assertIn(reverse("payments:index"), hrefs)
        self.assertIn(reverse("payments:record"), hrefs)
        self.assertIn(reverse("reports:by_class"), hrefs)
        self.assertNotIn(reverse("core:school_settings"), hrefs)

    def test_both_need_a_signed_in_account(self):
        for name in ("core:me", "core:services"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 302)


class PhoneHomeTests(PaymentsTestCase):
    def test_the_term_card_and_no_repeats_on_the_bursars_home(self):
        self.pay(self.ada, "20000")
        self.pay(self.ada, "1000", status=PaymentStatus.PENDING)
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("core:bursar_dashboard"))

        self.assertContains(response, 'class="sc-dhead sc-home-head"')
        self.assertContains(response, "Who still owes")
        self.assertContains(response, f'href="{reverse("payments:record")}">Record a payment')
        self.assertContains(response, "Hi, ")
        # The 16 Dec review of repeats: the payments to check are a task card
        # only, not also a link in the term card; the collected share is said
        # once, beside the bar; no shortcut tiles copy the bottom bar.
        self.assertContains(response, "1 payment to check", count=1)
        self.assertNotContains(response, "waiting to be checked")
        self.assertNotContains(response, "<small>Collected</small>")
        self.assertNotContains(response, 'class="action-card"')
        self.assertNotContains(response, 'class="service-card"')
        self.assertNotIn("phone_actions", response.context)

    def test_pending_receipts_become_a_to_do(self):
        self.pay(self.ada, "1000", status=PaymentStatus.PENDING)
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("core:bursar_dashboard"))

        # The to-dos card became a task card under the term card.
        self.assertNotContains(response, "Today's to-dos")
        self.assertContains(response, "1 payment to check")

    def test_owners_and_principals_get_it_too(self):
        for user, name in ((self.owner, "core:school_dashboard"),
                           (self.principal, "core:branch_dashboard")):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.get(reverse(name))
                self.assertContains(response, 'class="sc-dhead sc-home-head"')
                self.assertContains(response, "Who still owes")


class RepeatsReviewTests(PaymentsTestCase):
    """The 16 Dec review of repeated information on the home screens."""

    def test_the_bursar_gets_no_setup_card(self):
        # The four setup steps are the owner's; the card used to show blank
        # counts ("Finish setting up — of done") because nothing filled it in.
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("core:bursar_dashboard"))
        self.assertNotContains(response, "Finish setting up")

    def test_a_voided_payment_shows_once_in_recent_activity(self):
        payment = self.pay(self.ada, "5000")
        payment.status = PaymentStatus.VOID
        payment.save()
        self.client.force_login(self.owner)
        response = self.client.get(reverse("core:school_dashboard"))
        titles = [item["title"] for item in response.context["activity"]]
        name = self.ada.full_name
        self.assertIn(f"Voided for {name}", titles)
        self.assertNotIn(f"Recorded for {name}", titles)

    def test_the_owners_waiting_row_is_not_repeated_by_task_cards(self):
        self.pay(self.ada, "1000", status=PaymentStatus.PENDING, recorded_by=self.owner)
        self.client.force_login(self.owner)
        response = self.client.get(reverse("core:school_dashboard"))
        # An owner who records payments gets the task card, so the This week
        # card drops its own "Waiting to be checked" row.
        self.assertContains(response, "1 payment to check")
        self.assertNotContains(response, "Waiting to be checked")
