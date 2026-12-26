"""The phone flow: Students hub → Find a student → the student's profile.

Built on the payments fixtures: two campuses, JSS 1 at North priced at 50,000 a
term, Primary 1 at North with no fees, and Primary 1 at South priced at 30,000.
"""

from __future__ import annotations

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.families.balances import owed_by_family
from apps.families.models import Family, FamilyMembership
from apps.payments import balances
from apps.payments.tests import PaymentsTestCase


class StudentsHubTests(PaymentsTestCase):
    url = reverse("students:student_list")

    def test_the_plain_roster_carries_the_hub(self):
        self.pay(self.ada, "50000")
        self.client.force_login(self.principal)
        response = self.client.get(self.url)

        hub = response.context["hub"]
        self.assertTrue(response.context["show_hub"])
        self.assertContains(response, "Find a student")
        with self.as_user(self.principal):
            owing = balances.outstanding()
        self.assertEqual(hub["owing_count"], len(owing))
        self.assertEqual(hub["paid_count"], 1)
        self.assertNotContains(response, "Needs attention")
        # Only the term, the search and the add rows: no class picker on the hub.
        self.assertNotContains(response, "Select class")
        self.assertNotIn("class_list", response.context)
        self.assertNotContains(response, "?tab=")
        self.assertNotContains(response, "View all")
        # The desktop table keeps its Fee collection row; the phone hub adds no
        # link of its own (Fees by class is a Payments-tab tile, not here).
        self.assertEqual(response.content.decode().count(reverse("reports:by_class")), 1)

    def test_the_hub_offers_add_bulk_import_and_promote(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.url)
        for name in ("students:student_create", "students:student_import", "students:promote"):
            self.assertContains(response, reverse(name))
        self.assertNotContains(response, reverse("onboarding:snap"))

    def test_a_search_or_view_all_shows_the_table_instead(self):
        self.client.force_login(self.principal)
        for params in ({"all": "1"}, {"q": "Ada"}, {"page": "1"}):
            with self.subTest(params=params):
                response = self.client.get(self.url, params)
                self.assertFalse(response.context["show_hub"])
                self.assertNotIn("hub", response.context)

    def test_the_hub_costs_the_same_however_big_the_class(self):
        self.client.force_login(self.principal)
        url = self.url
        with CaptureQueriesContext(connection) as few:
            self.client.get(url)
        for index in range(8):
            self.make_student(f"N/2{index:02d}", f"More{index}", "Pupil", self.jss1)
        with CaptureQueriesContext(connection) as many:
            self.client.get(url)

        self.assertEqual(len(many), len(few))

    def test_classes_are_in_number_order_inside_a_band(self):
        from types import SimpleNamespace

        from .overview import _class_sort_key

        names = ["Primary 10", "Primary 5", "Pre-KG", "Primary 1", "JSS 1B", "JSS 1A"]
        ordered = sorted((SimpleNamespace(display_name=n) for n in names), key=_class_sort_key)
        self.assertEqual(
            [k.display_name for k in ordered],
            ["Pre-KG", "JSS 1A", "JSS 1B", "Primary 1", "Primary 5", "Primary 10"],
        )


class FindStudentTests(PaymentsTestCase):
    url = reverse("students:find")

    def test_classes_come_with_their_counts_and_a_default(self):
        self.client.force_login(self.principal)
        response = self.client.get(self.url)

        groups = response.context["class_groups"]
        rolls = {k.display_name: k.roll for g in groups for k in g["classes"]}
        self.assertEqual(rolls[self.jss1.display_name], 3)
        self.assertEqual(rolls[self.p1.display_name], 1)
        self.assertNotIn(self.south_p1.pk, {k.pk for g in groups for k in g["classes"]})
        self.assertIsNotNone(response.context["chosen"])

    def test_a_class_shows_who_owes(self):
        self.pay(self.ada, "50000")
        self.client.force_login(self.principal)
        response = self.client.get(self.url, {"class": self.jss1.pk})

        self.assertEqual(response.context["chosen"], self.jss1)
        states = {row.student: row.owes for row in response.context["rows"]}
        self.assertEqual(states, {self.ada: False, self.bola: True, self.chidi: True})
        self.assertEqual(response.context["owing_count"], 2)
        self.assertContains(response, reverse("students:student_detail", args=[self.bola.pk]))
        self.assertContains(response, 'aria-current="true"')

    def test_another_campus_class_is_not_opened(self):
        self.client.force_login(self.principal)
        response = self.client.get(self.url, {"class": self.south_p1.pk})

        self.assertNotEqual(response.context["chosen"], self.south_p1)
        self.assertNotIn(self.south_kid, [row.student for row in response.context["rows"]])

    def test_search_finds_a_parent_by_name(self):
        self.client.force_login(self.principal)
        response = self.client.get(self.url, {"q": "Parent of Bola"})

        self.assertEqual([row.student for row in response.context["rows"]], [self.bola])
        self.assertIsNone(response.context["chosen"])
        self.assertContains(response, "Results for")

    def test_the_page_costs_the_same_however_big_the_class(self):
        self.client.force_login(self.principal)
        url = self.url
        with CaptureQueriesContext(connection) as few:
            self.client.get(url)
        for index in range(8):
            self.make_student(f"N/1{index:02d}", f"Extra{index}", "Pupil", self.jss1)
        with CaptureQueriesContext(connection) as many:
            self.client.get(url)

        self.assertEqual(len(many), len(few))


class StudentProfilePhoneTests(PaymentsTestCase):
    def test_the_phone_profile_has_the_balance_and_actions(self):
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("students:student_detail", args=[self.ada.pk]))

        self.assertContains(response, f'{reverse("payments:record")}?student={self.ada.pk}')
        self.assertContains(response, reverse("payments:student_history", args=[self.ada.pk]))
        self.assertContains(response, "Fee breakdown")
        # Back goes to the Students screen.
        self.assertContains(response, f'href="{reverse("students:student_list")}"')
        # The bursar may not set a discount.
        self.assertNotContains(response, reverse("fees:adjustment_create", args=[self.ada.pk]))

    def test_the_owner_may_add_a_discount(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("students:student_detail", args=[self.ada.pk]))

        self.assertContains(response, reverse("fees:adjustment_create", args=[self.ada.pk]))


class FamilyBalanceTests(PaymentsTestCase):
    def test_each_family_on_a_page_gets_its_total(self):
        family = Family.all_objects.create(school=self.alpha, name="The Obis")
        empty = Family.all_objects.create(school=self.alpha, name="The Nobodies")
        for student in (self.ada, self.bola):
            FamilyMembership.all_objects.create(branch=self.north, family=family, student=student)
        self.pay(self.ada, "50000")

        with self.as_user(self.owner):
            result = owed_by_family([family, empty])

        self.assertEqual(result[family.pk].total_owed, 50000)
        self.assertEqual(result[family.pk].child_count, 2)
        self.assertEqual(result[empty.pk].child_count, 0)
        self.assertEqual(owed_by_family([]), {})


class FindSearchModeTests(PaymentsTestCase):
    url = reverse("students:find")

    def test_search_is_separate_from_class_lists(self):
        self.client.force_login(self.principal)
        response = self.client.get(self.url, {"q": ""})

        self.assertTrue(response.context["searching"])
        self.assertEqual(response.context["class_groups"], [])
        self.assertEqual(response.context["rows"], [])
        self.assertNotContains(response, "pick-heading")

        response = self.client.get(self.url)
        self.assertFalse(response.context["searching"])
        self.assertContains(response, "pick-heading")
        self.assertNotContains(response, 'id="find-q"')
