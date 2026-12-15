"""The public landing page, cut down to the owner's simplified design.

What matters functionally: every way in reaches a real route, the page is
light-only, it claims nothing that is not true yet, and it carries nothing the
simplified design does not. The chat widget and "Where did you hear about SchoolCord?"
post to apps/leads, tested in apps/leads/tests.py.
"""

from __future__ import annotations

import re

from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.core.branding import SUPPORT_WHATSAPP_URL
from apps.core.roles import Role

User = get_user_model()


class LandingTestCase(TestCase):
    def setUp(self):
        response = self.client.get(reverse("core:landing"))
        self.assertEqual(response.status_code, 200)
        self.html = response.content.decode()


class CallToActionTests(LandingTestCase):
    def test_login_goes_to_the_login_route_and_has_no_arrow(self):
        login = reverse("login")
        self.assertRegex(
            self.html, rf'<a href="{re.escape(login)}"[^>]*>\s*Log in'
        )
        self.assertNotIn("Login ↗", self.html)

    def test_add_your_school_goes_to_sign_up_and_pay_school_fees_to_the_parent_app(self):
        """The menu and the doors' buttons go straight to their pages."""
        signup, start = re.escape(reverse("core:signup")), re.escape(reverse("parents:start"))
        for label, href in (("Add your school", signup), ("Pay school fees", start)):
            with self.subTest(label=label):
                links = re.findall(rf'<a href="{href}"[^>]*>\s*{label}\s*</a>', self.html)
                self.assertEqual(len(links), 3)  # the menu, the phone menu and the door
        self.assertRegex(self.html, r'<a href="#contact"[^>]*>\s*Contact us\s*</a>')

    def test_run_your_school_is_now_add_your_school(self):
        self.assertNotIn("Run your school", self.html)

    def test_whatsapp_links_read_the_branding_config(self):
        self.assertEqual(
            self.html.count(f'href="{SUPPORT_WHATSAPP_URL}" target="_blank" rel="noopener"'),
            1,  # Contact us
        )

    def test_whatsapp_and_footer_use_the_real_support_line(self):
        self.assertEqual(SUPPORT_WHATSAPP_URL, "https://wa.me/2348135513401")
        self.assertIn('<a href="tel:+2348135513401"', self.html)
        self.assertIn("+234 813 551 3401", self.html)
        self.assertNotIn("800 SchoolCord", self.html)

    def test_nothing_points_at_the_demo_or_the_prices_any_more(self):
        """The owner's copy took the demo and the pricing off this page."""
        for gone in ('href="#live-demo"', 'href="#pricing"', 'id="live-demo"', 'id="pricing"',
                     "Try the demo", "demo-tour", "driver.js"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, self.html)


class LightOnlyTests(LandingTestCase):
    def test_the_page_is_locked_to_the_light_theme(self):
        self.assertIn('<html lang="en" class="h-full" data-theme="light" data-theme-lock>',
                      self.html)
        # The script that follows a stored choice or the OS is not on the page.
        self.assertNotIn("schoolcord-theme", self.html)

    def test_there_is_no_theme_switch(self):
        self.assertNotIn("data-theme-toggle", self.html)
        self.assertNotIn("data-theme-set", self.html)

    def test_other_pages_still_follow_the_theme(self):
        body = self.client.get(reverse("login")).content.decode()
        self.assertIn("schoolcord-theme", body)
        self.assertNotIn("data-theme-lock", body)


class DesignCleanupTests(LandingTestCase):
    def test_no_placeholder_badges_or_stock_photos(self):
        self.assertNotIn("Background Placeholder", self.html)
        self.assertNotIn("📷", self.html)
        self.assertNotIn("unsplash", self.html.lower())
        self.assertNotIn('src="image.png"', self.html)

    def test_no_cdn_tailwind_and_the_designs_fonts_are_loaded(self):
        self.assertNotIn("cdn.tailwindcss.com", self.html)
        # Served by us now, and declared in the stylesheet rather than the page.
        self.assertNotIn("fonts.googleapis.com", self.html)
        source = Path(settings.BASE_DIR, "assets", "app.css").read_text(encoding="utf-8")
        self.assertIn('font-family: "Plus Jakarta Sans"', source)
        self.assertIn('font-family: "Playfair Display"', source)

    def test_the_structured_data_is_still_there(self):
        self.assertIn('<script type="application/ld+json">', self.html)


class TruthfulCopyTests(LandingTestCase):
    """The prototype this page came from promised features SchoolCord does not
    have. None of those promises reaches the live page."""

    def test_no_bank_account_per_student_or_automatic_matching(self):
        lowered = self.html.lower()
        for claim in ("wema", "account number", "matched today", "matches the money",
                      "reconciled automatically", "reconcile themselves",
                      "matched and receipted on its own"):
            with self.subTest(claim=claim):
                self.assertNotIn(claim, lowered)

    def test_no_holiday_billing_promise(self):
        lowered = self.html.lower()
        self.assertNotIn("long vacation", lowered)
        self.assertNotIn("not the holiday", lowered)

    def test_no_parent_reminder_promise(self):
        """Parent reminders and notifications are not part of what the page
        sells: no reminder step, demo button, dialog or plan feature."""
        lowered = self.html.lower()
        for claim in ("reminder", "whatsapp-modal", "data-demo-remind",
                      "receipt sent to", "goes to the parent",
                      "communicate with parents"):
            with self.subTest(claim=claim):
                self.assertNotIn(claim, lowered)


class NoHeavyAnimationTests(LandingTestCase):
    """The dashboard's navy and mint, without the heavy animation."""

    def test_no_moving_background_or_effects_on_the_landing_page(self):
        for gone in ("js/vendor/23rd/", "js/landing.js", "data-sc-wash", "data-sc-typewriter",
                     "data-sc-iso", "data-sc-orb", "data-sc-stretch", "<canvas"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, self.html)

    def test_nothing_fades_in_on_scroll(self):
        self.assertNotIn("lp-reveal", self.html)
        self.assertNotIn("IntersectionObserver", self.html)

    def test_it_is_the_dashboards_navy_band_with_mint_buttons(self):
        self.assertIn('class="lp-band', self.html)
        self.assertIn("lp-btn lp-btn-mint lp-btn-lg", self.html)
        self.assertNotIn("lp-btn-lime", self.html)
        self.assertNotIn("#4a5fc0", self.html)
        source = Path(settings.BASE_DIR, "assets", "app.css").read_text(encoding="utf-8")
        band = re.search(r"\.lp-band \{([^}]*)\}", source).group(1)
        self.assertIn("#0f2547", band)  # the dashboard's panel navy


class SignedInVisitorTests(TestCase):
    def test_a_signed_in_user_is_still_sent_to_their_dashboard(self):
        user = User.objects.create_user(
            "platform", password="pw", role=Role.PLATFORM_OWNER
        )
        self.client.force_login(user)
        response = self.client.get(reverse("core:landing"))
        self.assertEqual(response.status_code, 302)


class SimplifiedPageTests(LandingTestCase):
    """The owner's simplified landing page, section by section, and nothing
    it leaves out."""

    def section(self, start, end):
        return self.html[self.html.index(start):self.html.index(end)]

    def test_the_hero(self):
        from apps.core.branding import PRODUCT_PROMISE, PRODUCT_SUBHEAD

        hero = self.section("<main", 'id="doors"')
        self.assertRegex(hero, r"<h1[^>]*>The School Office Made Easy</h1>")
        self.assertIn("Built for the people who run it every day.", hero)
        self.assertIn(PRODUCT_SUBHEAD, hero)
        self.assertIn(PRODUCT_PROMISE, hero)

    def test_two_doors(self):
        doors = self.section('id="doors"', 'id="why"')
        self.assertRegex(doors, r'data-door="parents"')
        self.assertRegex(doors, r'data-door="school"')
        for line in ("Pay school fees", "For parents. Pick your child's school and pay from home.",
                     "Add your school",
                     "For school owners: register your school and start collecting fees."):
            with self.subTest(line=line):
                self.assertIn(line, doors)
        self.assertIn(f'<a href="{reverse("parents:start")}" class="lp-btn', doors)
        self.assertIn(f'<a href="{reverse("core:signup")}" class="lp-btn', doors)

    def test_why_we_built_it(self):
        why = self.section('id="why"', 'id="contact"')
        self.assertIn("We built SchoolCord so schools can collect fees and keep records without "
                      "the daily strain.", why)
        self.assertIn("Our first school, Fulfilled Academy, runs its fee collection from one "
                      "clear record. Built on a real school office, by someone who grew up in one.",
                      why)
        self.assertNotIn("<a ", why)

    def test_contact_us(self):
        contact = self.section('id="contact"', "</main>")
        self.assertRegex(contact, r"<h2[^>]*>Contact us</h2>")
        self.assertIn("We're reachable whenever you need us. Chat with us on WhatsApp, call, or "
                      "send an email, and tell us who you are and what you need.", contact)
        self.assertRegex(contact, rf'href="{re.escape(SUPPORT_WHATSAPP_URL)}"[^>]*>Chat on WhatsApp</a>')
        self.assertRegex(contact, r'href="tel:\+2348135513401"[^>]*>Call \+234 813 551 3401</a>')
        self.assertRegex(contact, r'href="mailto:hello@theschoolcord.com"[^>]*>Email hello@theschoolcord.com</a>')

    def test_where_did_you_hear_about_cord_replaces_the_poll(self):
        contact = self.section('id="contact"', "</main>")
        self.assertIn(f'action="{reverse("leads:heard")}"', contact)
        self.assertIn("csrfmiddlewaretoken", contact)
        self.assertIn("Where did you hear about SchoolCord?", contact)
        for value, label in (("whatsapp", "WhatsApp"), ("facebook", "Facebook"),
                             ("instagram", "Instagram"), ("friend", "A friend or parent"),
                             ("school", "Another school"), ("google", "Google search"),
                             ("other", "Other")):
            with self.subTest(value=value):
                self.assertIn(f'name="source" value="{value}"', contact)
                self.assertIn(f"> {label}</label>", contact)
        for gone in ('id="poll"', reverse("leads:poll"), "Who are you?",
                     "What would make you try SchoolCord?", 'name="comment"', 'name="contact"'):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, contact)

    def test_the_chat_widget_stays(self):
        chat = self.html[self.html.index('id="lp-chat"'):self.html.index("</details>", self.html.index('id="lp-chat"'))]
        self.assertIn(f'action="{reverse("leads:chat")}"', chat)
        questions = ["Who are you?", "What is your school's name and location?",
                     "What do you need?", "Best way to reach you?"]
        positions = [chat.index(q) for q in questions]
        self.assertEqual(positions, sorted(positions))

    def test_nothing_the_simplified_design_leaves_out(self):
        for gone in (
            # The top strip and the old menu.
            "Reachable on WhatsApp, every day.", 'href="#features"', 'href="#term"',
            'href="#faq"', f'href="{reverse("core:about")}"',
            # The hero receipt, the parent link and the testimonial.
            "Fee receipt", "lp-parent-link", "<blockquote", "Mrs. G. Oveh",
            "Two doors, one clear path.",
            # What you get, the staff's day, the term steps and the questions.
            'id="features"', "What your office gets with SchoolCord.", 'id="your-day"',
            'id="term"', "Checked, then receipted", 'id="faq"', "Do I need a printer?",
            # The old footer's extras.
            "Social accounts", "On this page", "All rights reserved",
        ):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, self.html)

    def test_the_footer(self):
        footer = self.html[self.html.index("<footer"):self.html.index("</footer>")]
        self.assertIn("School fee management software, built in Nigeria for schools that "
                      "want their office to run calmly.", footer)
        self.assertIn("Phone", footer)
        self.assertIn(f'href="{reverse("core:privacy")}"', footer)
        self.assertRegex(footer, r"&copy; \d{4} SchoolCord\.")
