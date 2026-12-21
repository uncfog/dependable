from django.test import TestCase
from django.urls import reverse



class PricingPageTests(TestCase):
    def test_price_first_and_only_the_price_cards(self):
        page = self.client.get(reverse("pricing"))
        self.assertEqual(page.status_code, 200)
        for text in ("₦45,000", "₦60,000", "₦120,000", "₦250,000", "₦500,000", "40% off",
                     '<p class="price-hero-label">From</p>',
                     "<span>₦4,500</span><small>/week</small>",
                     f'<a href="{reverse("core:signup")}" class="sc-pill sc-pill-mint price-go">Go live</a>',
                     "Only 15 schools this term"):
            with self.subTest(text=text):
                self.assertContains(page, text)
        # The Setup, Founding School Cohort and Paying boxes are gone.
        for text in ("Founding School Cohort", "<b>Setup</b>", "<b>Paying</b>", "founder", "lot fee"):
            with self.subTest(text=text):
                self.assertNotContains(page, text)

    def test_no_phone_number_for_search_engines(self):
        """The page is indexed, so the owner's own WhatsApp number stays off it."""
        page = self.client.get(reverse("pricing"))
        self.assertNotContains(page, "0813 551 3401")
        self.assertNotContains(page, "wa.me/")

    def test_linked_from_the_form(self):
        from .testing import close_group

        close_group()  # the form shows only as the waitlist
        self.assertContains(self.client.get(reverse("founding:apply")), f'href="{reverse("pricing")}"')
