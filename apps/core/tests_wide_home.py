"""The home from lg up shows the phone home's content (19 Dec): the band says the
term and what is still owed, the count tiles open filtered lists, Who still owes
is on the left, and there is no Quick access.

26 Dec: Who still owes moved off the phone (core/_today.html took its spot
there), so it's now a wide-only card -- there was room for it alongside Today
on the left."""

from __future__ import annotations

from decimal import Decimal

from django.urls import reverse

from apps.payments.tests import PaymentsTestCase


class WideHomeTestCase(PaymentsTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # JSS 1 owes ₦50,000 a head: Ada pays it all, Bola part, Chidi nothing.
        cls.pay(cls.ada, "50000")
        cls.pay(cls.bola, "20000")

    def home(self):
        self.client.force_login(self.owner)
        return self.client.get(reverse("core:school_dashboard"))


class WideHomeTests(WideHomeTestCase):
    def test_the_band_names_the_term_and_what_is_still_owed(self):
        response = self.home()
        self.assertContains(response, "Still owed")
        self.assertContains(response, "First term")
        self.assertEqual(response.context["outstanding_total"], Decimal("110000"))

    def test_who_still_owes_is_on_the_wide_home_with_its_own_anchor(self):
        response = self.home()
        self.assertContains(response, 'id="who-owes-wide"')
        self.assertNotContains(response, 'id="who-owes"')  # the phone shows Today instead
        self.assertContains(response, 'href="?who=paid#who-owes-wide"')

    def test_there_is_no_quick_access(self):
        self.assertNotContains(self.home(), "Quick access")

    def test_each_count_tile_opens_its_filtered_list(self):
        response = self.home()
        students = reverse("students:student_list")
        for balance in ("paid", "partial", "unpaid"):
            with self.subTest(balance=balance):
                self.assertContains(response, f'href="{students}?status=active&amp;balance={balance}"')


class StudentListStateFilterTests(WideHomeTestCase):
    def names(self, balance):
        self.client.force_login(self.owner)
        response = self.client.get(
            reverse("students:student_list"), {"status": "active", "balance": balance}
        )
        self.assertEqual(response.status_code, 200)
        return sorted(row["student"].first_name for row in response.context["rows"])

    def test_part_paid_unpaid_and_paid_match_the_tiles(self):
        self.assertEqual(self.names("partial"), ["Bola"])
        self.assertEqual(self.names("unpaid"), ["Chidi", "Sade"])  # Sade: the other branch
        self.assertEqual(self.names("paid"), ["Ada"])
