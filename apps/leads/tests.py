"""The landing page's chat widget and "Where did you hear about CORD?", the
retired quick poll, and the platform owner's list."""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.core.navigation import nav_for
from apps.core.roles import Role

from .models import ChatEnquiry, HeardAbout, PollResponse

User = get_user_model()

CHAT = {
    "who": "parent",
    "school": "Fulfilled Academy, Udu",
    "need": "pay_fees",
    "question": "",
    "reach_by": "whatsapp",
    "contact": "0813 551 3401",
}
POLL = {"who": "bursar", "reason": "records", "comment": "Less paper, please."}
JSON = {"HTTP_ACCEPT": "application/json"}


class ChatTests(TestCase):
    def test_the_answers_are_kept_for_follow_up(self):
        response = self.client.post(reverse("leads:chat"), CHAT, **JSON)
        self.assertEqual(response.json(), {"ok": True, "errors": {}})
        enquiry = ChatEnquiry.objects.get()
        self.assertEqual(
            (enquiry.who, enquiry.school, enquiry.need, enquiry.reach_by, enquiry.contact),
            ("parent", "Fulfilled Academy, Udu", "pay_fees", "whatsapp", "0813 551 3401"),
        )
        self.assertIsNone(enquiry.handled_at)

    def test_without_script_it_goes_back_to_the_page_with_thanks(self):
        response = self.client.post(reverse("leads:chat"), CHAT, follow=True)
        self.assertRedirects(response, reverse("core:landing") + "#contact")
        self.assertContains(response, "We have your answers")

    def test_every_question_must_be_answered(self):
        for missing in ("who", "school", "need", "reach_by", "contact"):
            with self.subTest(missing=missing):
                data = dict(CHAT, **{missing: ""})
                response = self.client.post(reverse("leads:chat"), data, **JSON)
                self.assertEqual(response.status_code, 400)
                self.assertIn(missing, response.json()["errors"])
        self.assertFalse(ChatEnquiry.objects.exists())

    def test_the_contact_must_fit_the_way_to_reach_them(self):
        bad = (("email", "not-an-email"), ("whatsapp", "call me"), ("phone", "12"))
        for reach_by, contact in bad:
            with self.subTest(reach_by=reach_by):
                data = dict(CHAT, reach_by=reach_by, contact=contact)
                response = self.client.post(reverse("leads:chat"), data, **JSON)
                self.assertIn("contact", response.json()["errors"])
        ok = dict(CHAT, reach_by="email", contact="bursar@example.com")
        self.assertTrue(self.client.post(reverse("leads:chat"), ok, **JSON).json()["ok"])

    def test_an_answer_outside_the_choices_is_refused(self):
        response = self.client.post(reverse("leads:chat"), dict(CHAT, who="admin"), **JSON)
        self.assertEqual(response.status_code, 400)

    def test_a_bot_that_fills_the_hidden_field_is_thanked_and_ignored(self):
        response = self.client.post(reverse("leads:chat"), dict(CHAT, website="spam.example"), **JSON)
        self.assertTrue(response.json()["ok"])
        self.assertFalse(ChatEnquiry.objects.exists())

    def test_it_takes_posts_only(self):
        self.assertEqual(self.client.get(reverse("leads:chat")).status_code, 405)

    def test_it_needs_the_csrf_token(self):
        from django.test import Client

        strict = Client(enforce_csrf_checks=True)
        self.assertEqual(strict.post(reverse("leads:chat"), CHAT).status_code, 403)


class HeardTests(TestCase):
    def test_one_tap_is_kept_without_naming_anyone(self):
        response = self.client.post(reverse("leads:heard"), {"source": "school"}, **JSON)
        self.assertEqual(response.json(), {"ok": True, "errors": {}})
        answer = HeardAbout.objects.get()
        self.assertEqual(answer.source, "school")
        self.assertEqual(answer.get_source_display(), "Another school")
        self.assertEqual({f.name for f in HeardAbout._meta.fields}, {"id", "source", "created_at"})

    def test_every_chip_is_a_choice(self):
        for source in ("whatsapp", "facebook", "instagram", "friend", "school", "google", "other"):
            with self.subTest(source=source):
                self.assertTrue(self.client.post(reverse("leads:heard"), {"source": source}, **JSON).json()["ok"])
        self.assertEqual(HeardAbout.objects.count(), 7)

    def test_an_answer_is_needed_and_must_be_a_choice(self):
        for source in ("", "tiktok"):
            with self.subTest(source=source):
                response = self.client.post(reverse("leads:heard"), {"source": source}, **JSON)
                self.assertEqual(response.status_code, 400)
                self.assertIn("source", response.json()["errors"])
        self.assertFalse(HeardAbout.objects.exists())

    def test_without_script_it_goes_back_to_the_question_with_thanks(self):
        response = self.client.post(reverse("leads:heard"), {"source": "google"}, follow=True)
        self.assertRedirects(response, reverse("core:landing") + "#heard")
        self.assertContains(response, "Thank you for telling us where you heard about CORD.")

    def test_a_bot_that_fills_the_hidden_field_is_thanked_and_ignored(self):
        response = self.client.post(reverse("leads:heard"), {"source": "other", "website": "x"}, **JSON)
        self.assertTrue(response.json()["ok"])
        self.assertFalse(HeardAbout.objects.exists())

    def test_it_takes_posts_only_and_needs_the_csrf_token(self):
        from django.test import Client

        self.assertEqual(self.client.get(reverse("leads:heard")).status_code, 405)
        strict = Client(enforce_csrf_checks=True)
        self.assertEqual(strict.post(reverse("leads:heard"), {"source": "other"}).status_code, 403)


class PollTests(TestCase):
    def test_an_answer_is_kept_without_naming_anyone(self):
        response = self.client.post(reverse("leads:poll"), POLL, **JSON)
        self.assertTrue(response.json()["ok"])
        answer = PollResponse.objects.get()
        self.assertEqual((answer.who, answer.reason, answer.comment),
                         ("bursar", "records", "Less paper, please."))
        self.assertFalse(hasattr(answer, "contact"))

    def test_the_comment_is_optional_and_the_taps_are_not(self):
        self.assertTrue(self.client.post(reverse("leads:poll"), dict(POLL, comment=""), **JSON).json()["ok"])
        for missing in ("who", "reason"):
            with self.subTest(missing=missing):
                response = self.client.post(reverse("leads:poll"), dict(POLL, **{missing: ""}), **JSON)
                self.assertEqual(response.status_code, 400)

    def test_without_script_it_goes_back_to_the_poll(self):
        response = self.client.post(reverse("leads:poll"), POLL)
        self.assertRedirects(response, reverse("core:landing") + "#poll",
                             fetch_redirect_response=False)


@override_settings(RATE_LIMITS_ENABLED=True)
class RateLimitTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_one_address_cannot_flood_the_list(self):
        for _ in range(20):
            self.client.post(reverse("leads:poll"), POLL, **JSON)
        response = self.client.post(reverse("leads:poll"), POLL, **JSON)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(PollResponse.objects.count(), 20)


class PlatformEnquiriesTests(TestCase):
    def setUp(self):
        self.platform = User.objects.create_user("platform", password="pw", role=Role.PLATFORM_OWNER)
        self.client.post(reverse("leads:chat"), dict(CHAT, question="Do you take cash?", need="question"))
        self.client.post(reverse("leads:poll"), POLL)
        self.client.post(reverse("leads:poll"), dict(POLL, who="parent", reason="payments", comment=""))
        for source in ("school", "school", "google"):
            self.client.post(reverse("leads:heard"), {"source": source})

    def test_the_platform_owner_sees_where_they_heard_about_cord(self):
        self.client.force_login(self.platform)
        response = self.client.get(reverse("leads:platform"))
        self.assertEqual(response.context["heard_total"], 3)
        rows = {row["label"]: row["count"] for row in response.context["heard_rows"]}
        self.assertEqual(rows["Another school"], 2)
        self.assertEqual(rows["Google search"], 1)
        self.assertEqual(rows["Facebook"], 0)
        self.assertContains(response, "Where they heard about CORD")

    def test_the_platform_owner_reads_the_chats_and_the_poll(self):
        self.client.force_login(self.platform)
        response = self.client.get(reverse("leads:platform"))
        self.assertContains(response, "Fulfilled Academy, Udu")
        self.assertContains(response, "Do you take cash?")
        self.assertContains(response, "0813 551 3401")
        self.assertContains(response, "Less paper, please.")
        self.assertEqual(response.context["poll_total"], 2)
        rows = {row["label"]: row["cells"] for row in response.context["poll_rows"]}
        self.assertEqual(rows["Bursar"], [0, 1, 0])
        self.assertEqual(rows["Parent"], [1, 0, 0])

    def test_an_enquiry_can_be_marked_followed_up_and_opened_again(self):
        self.client.force_login(self.platform)
        enquiry = ChatEnquiry.objects.get()
        self.client.post(reverse("leads:handle", args=[enquiry.pk]))
        enquiry.refresh_from_db()
        self.assertIsNotNone(enquiry.handled_at)
        self.client.post(reverse("leads:handle", args=[enquiry.pk]))
        enquiry.refresh_from_db()
        self.assertIsNone(enquiry.handled_at)

    def test_nobody_else_can_read_them(self):
        owner = User.objects.create_user("owner", password="pw", role=Role.SCHOOL_OWNER)
        self.client.force_login(owner)
        self.assertEqual(self.client.get(reverse("leads:platform")).status_code, 302)
        enquiry = ChatEnquiry.objects.get()
        self.client.post(reverse("leads:handle", args=[enquiry.pk]))
        enquiry.refresh_from_db()
        self.assertIsNone(enquiry.handled_at)
        self.client.logout()
        response = self.client.get(reverse("leads:platform"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])

    def test_it_is_in_the_platform_menu_only(self):
        def hrefs(role):
            return [item.href for section in nav_for(role) for item in section.items]

        self.assertIn(reverse("leads:platform"), hrefs(Role.PLATFORM_OWNER))
        self.assertNotIn(reverse("leads:platform"), hrefs(Role.SCHOOL_OWNER))


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    LEAD_ALERT_EMAILS=["hello@theschoolcord.com"],
    PUBLIC_BASE_URL="https://theschoolcord.com",
)
class ChatAlertTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_a_finished_chat_emails_hello_for_follow_up(self):
        self.client.post(reverse("leads:chat"), dict(CHAT, question="How do I start?"), **JSON)
        self.assertEqual(len(mail.outbox), 1)
        alert = mail.outbox[0]
        self.assertEqual(alert.to, ["hello@theschoolcord.com"])
        self.assertIn("0813 551 3401", alert.subject)
        self.assertIn("Fulfilled Academy, Udu", alert.body)
        self.assertIn("How do I start?", alert.body)
        self.assertIn("WhatsApp", alert.body)
        self.assertIn("https://theschoolcord.com" + reverse("leads:platform"), alert.body)
        self.assertEqual(alert.reply_to, [])

    def test_an_email_contact_can_be_replied_to_directly(self):
        self.client.post(reverse("leads:chat"), dict(CHAT, reach_by="email", contact="bursar@example.com"), **JSON)
        self.assertEqual(mail.outbox[0].reply_to, ["bursar@example.com"])

    def test_no_alert_for_an_unfinished_chat_or_a_bot(self):
        self.client.post(reverse("leads:chat"), dict(CHAT, contact=""), **JSON)
        self.client.post(reverse("leads:chat"), dict(CHAT, website="spam.example"), **JSON)
        self.assertEqual(mail.outbox, [])

    def test_a_mail_failure_does_not_lose_the_enquiry(self):
        from unittest import mock

        with mock.patch("apps.leads.alerts.EmailMessage.send", side_effect=RuntimeError("down")):
            response = self.client.post(reverse("leads:chat"), CHAT, **JSON)
        self.assertTrue(response.json()["ok"])
        self.assertTrue(ChatEnquiry.objects.exists())
