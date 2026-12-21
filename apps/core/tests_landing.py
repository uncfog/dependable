"""The splash (design/schoolcord-prototype.html, screen 1) and Add your school.

What matters: the copy is the prototype's word for word, every way in reaches a
real route, Log in is the staff sign-in, the photo is the original file, and the
page claims nothing that is not true.
"""

from __future__ import annotations

from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.core.branding import SUPPORT_WHATSAPP_URL
from apps.core.roles import Role
from apps.leads.models import HeardAbout, SchoolLead

User = get_user_model()


class SplashTestCase(TestCase):
    def setUp(self):
        response = self.client.get(reverse("core:landing"))
        self.assertEqual(response.status_code, 200)
        self.html = response.content.decode()


class SplashCopyTests(SplashTestCase):
    def test_the_prototype_copy_word_for_word(self):
        for text in (
            "School fees and termly results, <em>finally all in one place.</em>",
            "Fees and results",
            "No more digging through WhatsApp for old bank tellers",
            "Every transaction organised",
            "Stress-free result checking",
            "Built for busy parents and school admins",
            "Run a school on SchoolCord?",
            "Paid straight to the school&rsquo;s account.",
            "&copy; 2026 SchoolCord &middot;",
        ):
            with self.subTest(text=text):
                self.assertIn(text, self.html)

    def test_three_ways_in(self):
        self.assertRegex(self.html, rf'href="{reverse("parents:find_school")}">Parents: pay school fees</a>')
        self.assertRegex(self.html, rf'href="{reverse("login")}">Log in</a>')
        self.assertRegex(self.html, rf'href="{reverse("core:signup")}">Join the Founding School Cohort</a>')
        self.assertIn("Only 15 schools this term · set up in minutes", self.html)
        self.assertNotIn(">Add your school</a>", self.html)
        self.assertRegex(self.html, rf'href="{reverse("core:privacy")}">Privacy policy</a>')

    def test_no_help_button_on_the_front_page(self):
        # Help and support is in each signed-in user's account settings.
        self.assertNotIn("Need help?", self.html)
        self.assertNotIn("wa.me/", self.html)
        self.assertEqual(SUPPORT_WHATSAPP_URL, "https://wa.me/2348135513401")

    def test_the_original_classroom_photo_not_an_embedded_one(self):
        self.assertIn("img/hero-classroom.jpg", self.html)
        self.assertNotIn("data:image", self.html)

    def test_no_sample_data_or_demo(self):
        for gone in ("Demo data", "Fulfilled Academy", "Sample Bank", "0123456789"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, self.html)

    def test_light_only_and_no_external_fonts(self):
        self.assertIn('data-theme="light" data-theme-lock', self.html)
        self.assertNotIn("fonts.googleapis.com", self.html)
        tokens = Path(settings.BASE_DIR, "static", "css", "tokens.css").read_text(encoding="utf-8")
        for family in ("Fraunces", "DM Sans", "DM Mono"):
            self.assertIn('font-family: "%s"' % family, tokens)

    def test_the_design_tokens_live_in_the_shared_stylesheet(self):
        tokens = Path(settings.BASE_DIR, "static", "css", "tokens.css").read_text(encoding="utf-8")
        for token in ("--c-cream: #FBFAF6", "--c-white: #FFFFFF", "--c-soft: #F1EFE7",
                      "--c-navy: #12203A", "--c-muted: #566074", "--c-faint: #8A91A2",
                      "--c-green: #1B6B4F", "--c-green-tint: #E7F1EC", "--c-line: #D9D5CA",
                      "--c-line-2: #E4E1D8", "--c-error: #B42318", "--c-error-tint: #FDECEA",
                      "--c-warning: #8A5A00", "--c-warning-tint: #FFF4DB",
                      "--r-button: 14px", "--r-card: 20px"):
            with self.subTest(token=token):
                self.assertIn(token, tokens)
        source = Path(settings.BASE_DIR, "assets", "app.css").read_text(encoding="utf-8")
        for token in ("--sc-navy: var(--c-navy)", "--sc-page: var(--c-cream)",
                      "--sc-line: var(--c-line)", "--sc-col: 430px"):
            with self.subTest(token=token):
                self.assertIn(token, source)
        # Not repeated inline on the page.
        self.assertNotIn("#1b6b4f", self.html.lower())

    def test_structured_data_stays(self):
        self.assertIn('<script type="application/ld+json">', self.html)


class SignedInVisitorTests(TestCase):
    def test_a_signed_in_user_is_still_sent_to_their_dashboard(self):
        user = User.objects.create_user("platform", password="pw", role=Role.PLATFORM_OWNER)
        self.client.force_login(user)
        response = self.client.get(reverse("core:landing"))
        self.assertEqual(response.status_code, 302)


class AddYourSchoolTests(TestCase):
    url = reverse("leads:add_school")

    def test_the_form_and_its_chips(self):
        html = self.client.get(self.url).content.decode()
        self.assertIn("For school owners: register your school and start collecting fees.", html)
        self.assertIn("csrfmiddlewaretoken", html)
        for chip in ("WhatsApp", "Facebook", "Instagram", "A friend or parent",
                     "Another school", "Google search", "Other"):
            with self.subTest(chip=chip):
                self.assertIn(f"<span>{chip}</span>", html)

    def test_saving_keeps_the_lead_and_the_chip(self):
        response = self.client.post(self.url, {
            "school_name": "Bright Stars", "contact_name": "Ngozi Ade",
            "phone": "0803 123 4567", "heard_from": "instagram",
        })
        self.assertRedirects(response, reverse("leads:add_school_done"))
        lead = SchoolLead.objects.get()
        self.assertEqual((lead.school_name, lead.heard_from), ("Bright Stars", "instagram"))
        self.assertEqual(HeardAbout.objects.get().source, "instagram")
        done = self.client.get(response.url).content.decode()
        self.assertIn("Your school is on the list", done)
        self.assertIn("+234 813 551 3401", done)
        self.assertIn("hello@theschoolcord.com", done)

    def test_every_field_is_needed(self):
        response = self.client.post(self.url, {"school_name": "Bright Stars"})
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "Please fill in every field.", status_code=400)
        self.assertFalse(SchoolLead.objects.exists())

    def test_a_bot_filling_the_honeypot_is_thanked_and_dropped(self):
        self.client.post(self.url, {
            "school_name": "x", "contact_name": "y", "phone": "08031234567", "website": "spam",
        })
        self.assertFalse(SchoolLead.objects.exists())

    def test_the_platform_owner_sees_it(self):
        SchoolLead.objects.create(school_name="Bright Stars", contact_name="Ngozi", phone="0803")
        owner = User.objects.create_user("p", password="pw", role=Role.PLATFORM_OWNER)
        self.client.force_login(owner)
        self.assertContains(self.client.get(reverse("leads:platform")), "Bright Stars")


class AddYourSchoolCsrfTests(TestCase):
    def test_the_post_needs_a_csrf_token(self):
        from django.test import Client

        client = Client(enforce_csrf_checks=True)
        response = client.post(reverse("leads:add_school"), {
            "school_name": "a", "contact_name": "b", "phone": "08031234567",
        })
        self.assertEqual(response.status_code, 403)

