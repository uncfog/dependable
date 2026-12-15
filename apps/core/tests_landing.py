"""The public landing page, built from the owner's landing prototype.

What matters functionally: every way in reaches a real route, the page is
light-only, and it claims nothing that is not true yet. The chat widget and the
quick poll it posts to are tested in apps/leads/tests.py.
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

    def test_every_set_up_and_plan_button_goes_to_signup(self):
        signup = reverse("core:signup")
        for label in ("Set up my school", "Take the first step to set up your school",
                      "Create my school account"):
            with self.subTest(label=label):
                pattern = (
                    rf'<a href="{re.escape(signup)}"[^>]*>\s*(<span>)?'
                    rf"{re.escape(label)}"
                )
                self.assertRegex(self.html, pattern)

    def test_whatsapp_links_read_the_branding_config(self):
        self.assertEqual(
            self.html.count(f'href="{SUPPORT_WHATSAPP_URL}" target="_blank" rel="noopener"'),
            3,  # the top strip, the questions and Contact us
        )

    def test_whatsapp_and_footer_use_the_real_support_line(self):
        self.assertEqual(SUPPORT_WHATSAPP_URL, "https://wa.me/2348135513401")
        self.assertIn('<a href="tel:+2348135513401"', self.html)
        self.assertIn("+234 813 551 3401", self.html)
        self.assertNotIn("800 CORD", self.html)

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

    def test_the_testimonial_is_readable_size(self):
        quote = re.search(r'<blockquote class="([^"]*)"', self.html).group(1)
        self.assertIn("text-sm", quote)
        self.assertIn("sm:text-base", quote)
        self.assertNotIn("text-[11px]", quote)

    def test_the_testimonial_holds_the_name_and_a_true_line(self):
        figure = self.html[self.html.index("<figure"):self.html.index("</figure>")]
        self.assertIn("Mrs. G. Oveh", figure)
        self.assertIn("Built for Nigerian schools, from Warri", figure)
        self.assertIn("<figcaption", figure)

    def test_the_structured_data_is_still_there(self):
        self.assertIn('<script type="application/ld+json">', self.html)


class TruthfulCopyTests(LandingTestCase):
    """The prototype this page came from promised features CORD does not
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

    def test_it_says_what_the_bursar_does(self):
        self.assertIn("only once it is checked against the bank", self.html)
        self.assertIn("Checked, then receipted", self.html)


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


class OwnersSchoolTests(LandingTestCase):
    def test_the_hero_receipt_is_from_the_owners_school(self):
        self.assertIn("Fulfilled Academy, Ekete Inland, Udu", self.html)
        self.assertNotIn("Sample school", self.html)


class NewCopyTests(LandingTestCase):
    """The owner's landing-page copy, section by section."""

    def test_the_hero(self):
        from apps.core.branding import PRODUCT_PROMISE

        self.assertIn("The school office, made easy. Built for the people who run it every day.",
                      self.html)
        self.assertIn("the thread that holds your school’s fees together.", self.html)
        self.assertIn(PRODUCT_PROMISE, self.html)

    def test_the_features(self):
        for line in ("What your office gets with CORD.",
                     "Fees collected seamlessly.",
                     "Payment records kept in order, term after term.",
                     "Parents can pay from the comfort of their home, without calling the office.",
                     "so whoever handles fees works from one clear record."):
            with self.subTest(line=line):
                self.assertIn(line, self.html)

    def test_the_staff_and_trust_sections(self):
        self.assertIn("Your day becomes lighter with every payment recorded as it comes in.",
                      self.html)
        self.assertIn("From the morning count to the end-of-term report, the work stays organized.",
                      self.html)
        self.assertIn("We built CORD so schools can collect fees and keep records without "
                      "the daily strain.", self.html)
        self.assertIn("Our first school, Fulfilled Academy, runs its fee collection", self.html)

    def test_the_questions(self):
        for question in ("Do I need a printer?",
                         "Can I pay my child&#x27;s fees from anywhere in Nigeria?",
                         "Is my payment safe?",
                         "What if my child&#x27;s school isn&#x27;t on CORD yet?"):
            with self.subTest(question=question):
                self.assertIn(question.replace("&#x27;", "'"), self.html)
        self.assertIn("The cord never holds the money.", self.html)
        # Pricing left the page, and its question with it.
        self.assertNotIn("How does my school pay for a plan?", self.html)

    def test_parents_have_a_way_in_on_every_screen(self):
        start = reverse("parents:start")
        # Under the hero buttons, which no breakpoint hides.
        self.assertRegex(self.html, rf'<a href="{re.escape(start)}" class="lp-parent-link[^"]*"')
        hero = self.html[self.html.index("<main"):self.html.index('id="features"')]
        self.assertIn("Pay your child", hero)

    def test_the_term_steps_stay_without_the_paper_lines(self):
        self.assertIn('id="term"', self.html)
        for step in ("Set each class&#x27;s fees", "Transfers start arriving",
                     "Checked, then receipted", "See exactly what is still owed",
                     "You see the whole term"):
            with self.subTest(step=step):
                self.assertIn(step.replace("&#x27;", "'"), self.html)
        for gone in ("On paper:", "lp-term-paper", "One school term, without the paperwork."):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, self.html)

    def test_the_menu_says_how_a_term_runs_not_fee_recovery(self):
        self.assertIn('<a href="#term" class="hover:underline">How a term runs</a>', self.html)
        for gone in ("Fee recovery", "Recover your unpaid fees", 'id="calculator"',
                     "calc-students", "How much could your school recover?", "18% to 25%"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, self.html)

    def test_claims_that_are_not_true_yet_are_gone(self):
        for gone in ("98.4%", "Fee Reconciled", "36 states", "all 36"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, self.html)
        self.assertIn("Built for Nigerian schools, from Warri", self.html)
        self.assertIn("Reachable on WhatsApp, every day.", self.html)

    def test_two_doors(self):
        doors = self.html[self.html.index('id="doors"'):self.html.index('id="features"')]
        self.assertIn("Two doors, one clear path.", doors)
        self.assertRegex(doors, rf'<a href="{re.escape(reverse("parents:start"))}"[^>]*data-door="parents"')
        self.assertRegex(doors, rf'<a href="{re.escape(reverse("core:signup"))}"[^>]*data-door="school"')
        for line in ("Pay school fees", "For parents. Pick your child&#x27;s school and pay from home.",
                     "Run your school",
                     "For school owners, bursars and staff who run the office every day."):
            with self.subTest(line=line):
                self.assertIn(line.replace("&#x27;", "'"), doors)

    def test_contact_us(self):
        contact = self.html[self.html.index('id="contact"'):self.html.index("</main>")]
        self.assertIn("We&#x27;re reachable whenever you need us.".replace("&#x27;", "'"), contact)
        self.assertIn("tell us who you are and what you need.", contact)
        self.assertIn(f'href="{SUPPORT_WHATSAPP_URL}"', contact)
        self.assertIn('href="tel:+2348135513401"', contact)
        self.assertIn('href="mailto:', contact)
        for label in ("Chat with us on WhatsApp", "Call", "Email"):
            with self.subTest(label=label):
                self.assertIn(f"<b>{label}</b>", contact)
        self.assertIn('<a href="#contact" class="hover:underline">Contact</a>', self.html)

    def test_the_chat_widget_asks_the_four_questions_in_order(self):
        chat = self.html[self.html.index('id="lp-chat"'):self.html.index("</details>", self.html.index('id="lp-chat"'))]
        self.assertIn(f'action="{reverse("leads:chat")}"', chat)
        self.assertIn("csrfmiddlewaretoken", chat)
        questions = ["Who are you?", "What is your school&#x27;s name and location?",
                     "What do you need?", "Best way to reach you?"]
        positions = [chat.index(q.replace("&#x27;", "'")) for q in questions]
        self.assertEqual(positions, sorted(positions))
        for value in ("parent", "bursar", "owner", "staff", "pay_fees", "set_up", "question",
                      "whatsapp", "phone", "email"):
            with self.subTest(value=value):
                self.assertIn(f'value="{value}"', chat)

    def test_the_quick_poll_is_separate_from_the_chat(self):
        poll = self.html[self.html.index('id="poll"'):self.html.index('id="faq"')]
        self.assertIn(f'action="{reverse("leads:poll")}"', poll)
        self.assertNotIn('id="lp-chat"', poll)
        for line in ("Who are you?", "What would make you try CORD? Tap one.",
                     "Parent payments", "Easier records", "Setting up a school",
                     "(optional)"):
            with self.subTest(line=line):
                self.assertIn(line, poll)
        self.assertNotIn('name="contact"', poll)
