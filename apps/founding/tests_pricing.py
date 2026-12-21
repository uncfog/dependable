from django.test import TestCase
from django.urls import reverse

from . import config


class PricingPageTests(TestCase):
    def test_tiers_setup_and_perks(self):
        page = self.client.get(reverse("pricing"))
        self.assertEqual(page.status_code, 200)
        for text in ("₦45,000", "₦60,000", "₦120,000", "₦250,000", "₦500,000",
                     "Pick a pass", "40% off",
                     "Free setup, in minutes",
                     "One feature vote every term",
                     "Your price held for 3 terms, then increases capped at 15% a year",
                     "Founding School Cohort status", "There is no charge for the long August and September vacation.",
                     "Join the Founding School Cohort"):
            with self.subTest(text=text):
                self.assertContains(page, text)
        self.assertNotContains(page, "founder")
        self.assertNotContains(page, "lot fee")

    def test_no_phone_number_for_search_engines(self):
        """The page is indexed, so the owner's own WhatsApp number stays off it."""
        page = self.client.get(reverse("pricing"))
        self.assertNotContains(page, "0813 551 3401")
        self.assertNotContains(page, "wa.me/")

    def test_setup_fee_shown_when_set(self):
        original = config.SETUP_FEE
        config.SETUP_FEE = 150_000
        try:
            page = self.client.get(reverse("pricing"))
        finally:
            config.SETUP_FEE = original
        self.assertContains(page, "Free (worth ₦150,000)")

    def test_linked_from_the_form(self):
        from .testing import close_group

        close_group()  # the form shows only as the waitlist
        self.assertContains(self.client.get(reverse("founding:apply")), f'href="{reverse("pricing")}"')
