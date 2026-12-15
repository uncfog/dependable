"""The screens the navy-and-mint redesign added.

The Record Payment hub, the payment form opened from it, Fees by class, Me, All
services and the phone home's tiles. Built on the payments fixtures: two campuses
of one school, with JSS 1 at North priced at 50,000 a term.
"""

from __future__ import annotations

from decimal import Decimal

from django.urls import reverse

from apps.payments.models import PaymentMethod, PaymentStatus
from apps.reports import reporting

from .tests import PaymentsTestCase


class RecordHubTests(PaymentsTestCase):
    url = reverse("payments:new")

    def test_lists_every_way_money_comes_in(self):
        self.client.force_login(self.bursar)
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        for title in ("Cash at the Bursary", "Transfer to School Account",
                      "POS / Card Payment", "Upload Payment Slip"):
            self.assertContains(response, title)
        self.assertContains(response, reverse("payments:record") + "?method=cash")
        # Bank-alert matching is not built: it must not be offered.
        self.assertNotContains(response, "bank alert")

    def test_a_chosen_child_rides_along_into_every_method(self):
        self.client.force_login(self.bursar)
        response = self.client.get(self.url, {"student": self.ada.pk})

        self.assertEqual(response.context["student"], self.ada)
        self.assertContains(response, f"?method=pos&amp;student={self.ada.pk}")
        self.assertContains(response, "Ada Obi")

    def test_the_search_finds_children_in_scope_only(self):
        self.client.force_login(self.bursar)
        response = self.client.get(self.url, {"q": "a"})

        found = set(response.context["matches"])
        self.assertIn(self.ada, found)
        self.assertNotIn(self.south_kid, found)

    def test_a_search_with_no_match_says_so(self):
        self.client.force_login(self.bursar)
        response = self.client.get(self.url, {"q": "zzzz"})

        self.assertContains(response, "No active student matches")

    def test_another_campus_child_cannot_be_chosen(self):
        self.client.force_login(self.bursar)
        response = self.client.get(self.url, {"student": self.south_kid.pk})

        self.assertIsNone(response.context["student"])

    def test_receipts_waiting_are_one_tap_away(self):
        self.pay(self.ada, "1000", status=PaymentStatus.PENDING)
        self.client.force_login(self.bursar)
        response = self.client.get(self.url)

        self.assertContains(response, "Check 1 receipt")
        self.assertContains(response, reverse("payments:pending"))

    def test_signed_out_is_sent_to_sign_in(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)


class MethodPreselectTests(PaymentsTestCase):
    url = reverse("payments:record")

    def test_cash_is_chosen_and_confirms_straight_away(self):
        self.client.force_login(self.bursar)
        response = self.client.get(self.url, {"method": "cash", "student": self.ada.pk})

        form = response.context["form"]
        self.assertEqual(form.initial["method"], PaymentMethod.CASH)
        self.assertTrue(form.initial["confirm_now"])
        self.assertEqual(response.context["page_title"], "Cash at the Bursary")
        self.assertContains(response, "Record &amp; issue receipt")

    def test_a_slip_is_a_transfer_held_for_checking(self):
        self.client.force_login(self.bursar)
        response = self.client.get(self.url, {"method": "slip"})

        form = response.context["form"]
        self.assertEqual(form.initial["method"], PaymentMethod.TRANSFER)
        self.assertFalse(form.initial["confirm_now"])
        self.assertContains(response, "teller or transfer receipt")

    def test_an_unknown_method_changes_nothing(self):
        self.client.force_login(self.bursar)
        response = self.client.get(self.url, {"method": "crypto"})

        self.assertNotIn("method", response.context["form"].initial)
        self.assertEqual(response.context["page_title"], "Record a payment")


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
        self.assertIn(reverse("payments:new"), hrefs)
        self.assertIn(reverse("reports:by_class"), hrefs)
        self.assertNotIn(reverse("core:school_settings"), hrefs)

    def test_both_need_a_signed_in_account(self):
        for name in ("core:me", "core:services"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 302)


class PhoneHomeTests(PaymentsTestCase):
    def test_the_hero_card_and_tiles_are_on_the_bursars_home(self):
        self.pay(self.ada, "20000")
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("core:bursar_dashboard"))

        # The prototype's dashboard header replaced the hero card.
        self.assertContains(response, 'class="sc-dhead sc-home-head"')
        self.assertContains(response, "You see the whole term")
        self.assertContains(response, "See exactly what is still owed")
        self.assertContains(response, f'href="{reverse("payments:quick")}">Record a payment')
        labels = [tile["label"] for tile in response.context["phone_actions"]]
        self.assertEqual(labels[0], "Students")
        self.assertNotIn("Record", labels)
        services = [tile["label"] for tile in response.context["phone_services"]]
        self.assertNotIn("Family payments", services)
        self.assertNotIn("Daily payments", services)
        # The Outstanding page is gone: the Students class list shows who owes.
        self.assertNotIn("Outstanding", labels)
        self.assertNotIn("Outstanding", services)
        # Families moved up to the action row, so it is never in the grid.
        self.assertNotIn("Families", services)
        self.assertEqual(response.context["phone_services"][-1]["href"],
                         reverse("core:services"))
        self.assertContains(response, "Hi, ")

    def test_pending_receipts_become_a_to_do(self):
        self.pay(self.ada, "1000", status=PaymentStatus.PENDING)
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("core:bursar_dashboard"))

        self.assertContains(response, "Today's to-dos")
        self.assertContains(response, "Check 1 receipt")

    def test_owners_and_principals_get_it_too(self):
        for user, name in ((self.owner, "core:school_dashboard"),
                           (self.principal, "core:branch_dashboard")):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.get(reverse(name))
                self.assertContains(response, 'class="action-card"')
                self.assertIn("owing_count", response.context)
