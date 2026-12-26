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

    def test_the_menu_is_grouped_by_what_it_is_for(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("core:services"))

        self.assertEqual(response.context["page_title"], "Menu")
        groups = {g["name"]: [t["href"] for t in g["tiles"]] for g in response.context["groups"]}
        names = list(groups)
        self.assertEqual(names[:4], ["Money", "People", "School", "Reports"])
        self.assertIn(reverse("payments:record"), groups["Money"])
        self.assertIn(reverse("students:student_list"), groups["People"])
        self.assertIn(reverse("fees:term_list"), groups["School"])
        self.assertIn(reverse("accounts:settings"), groups["Settings"])
        every = [href for hrefs in groups.values() for href in hrefs]
        self.assertEqual(len(every), len(set(every)), "no page twice")
        self.assertNotIn("Overview", names)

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
        # "Who still owes" moved to Students; the phone's own copy of it (not
        # the laptop's who-owes-wide, still there in the same response) is
        # gone, and "Today" -- the prototype's name for this spot -- replaced it.
        self.assertNotContains(response, 'id="who-owes"')
        self.assertContains(response, 'id="who-owes-wide"')
        self.assertContains(response, "Today")
        self.assertContains(response, f'href="{reverse("payments:record")}" data-tour="record-phone">Record a payment')
        # No navigation tiles on the home: the bottom bar and Me reach every page.
        self.assertNotIn("phone_actions", response.context)
        self.assertNotContains(response, 'class="action-card"')
        self.assertNotContains(response, 'class="service-card"')
        self.assertContains(response, "Hi, ")

    def test_the_owners_home_marks_what_waits_for_the_tour(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("core:school_dashboard"))
        self.assertContains(response, 'data-tour="waiting"')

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
                self.assertNotContains(response, 'id="who-owes"')
                self.assertContains(response, "Today")
                self.assertContains(response, 'data-tour="record-phone"')
                self.assertNotContains(response, 'class="action-card"')
                self.assertIn("owing_count", response.context)
