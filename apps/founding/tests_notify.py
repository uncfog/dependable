from unittest import mock

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import PioneerApplication
from .testing import close_group
from .tests_apply import valid_data


@override_settings(
    PUBLIC_BASE_URL="https://www.theschoolcord.com",
    FOUNDING_NOTIFY_EMAIL="owner@example.com",
    TELEGRAM_BOT_TOKEN="123:abc",
    TELEGRAM_CHAT_ID="42",
)


class NewApplicationNotifyTests(TestCase):
    def setUp(self):
        close_group()

    def apply(self):
        with mock.patch("apps.founding.notify.telegram_call", return_value={"ok": True}) as call:
            self.client.post(reverse("founding:apply"), valid_data())
        return call

    def test_applicant_gets_the_same_quote(self):
        # Quotes now come only from before the one front door; send one directly.
        from django.utils import timezone

        from .models import PioneerSettings
        from .notify import notify_new_application
        from .testing import make_application

        PioneerSettings.objects.update(cohort_closes_on=None)
        with mock.patch("apps.founding.notify.telegram_call", return_value={"ok": True}):
            notify_new_application(make_application(when=timezone.now()))
        message = next(m for m in mail.outbox if m.to == ["ada@example.com"])
        self.assertIn("₦60,000 a term", message.subject)
        self.assertNotIn("lot fee", message.body)
        for line in (
            "Based on 200 students at ₦50,000 a term, your SchoolCord price is ₦60,000 a term. "
            "We'll confirm this on your setup call.",
            "Founding price:        40% off your first three terms",
            "Sign up, import your students, pick a pass and pay for it by bank transfer.",
            "Can't onboard you? Full refund.",
            "See your quote any time: https://www.theschoolcord.com/founding/quote/",
        ):
            self.assertIn(line, message.body)
        self.assertEqual(message.alternatives[0][1], "text/html")

    def test_no_email_given_sends_no_quote_email(self):
        with mock.patch("apps.founding.notify.telegram_call", return_value={"ok": True}):
            self.client.post(reverse("founding:apply"), valid_data(email=""))
        self.assertEqual([m.to for m in mail.outbox], [["owner@example.com"]])

    def test_owner_gets_email_and_telegram(self):
        call = self.apply()
        owner = next(m for m in mail.outbox if m.to == ["owner@example.com"])
        self.assertIn("Bright Future School", owner.subject)
        app = PioneerApplication.objects.get()
        self.assertIn(f"/admin/founding/pioneerapplication/{app.pk}/change/", owner.body)
        method, payload = call.call_args.args
        self.assertEqual(method, "sendMessage")
        self.assertEqual(payload["chat_id"], "42")
        self.assertIn("Bright Future School", payload["text"])
        for part in ("Tier 2", "₦60,000 a term", "0803 123 4567"):
            self.assertIn(part, payload["text"])

    def test_chat_from_pioneer_settings_wins(self):
        from .models import PioneerSettings

        s = PioneerSettings.load()
        s.telegram_chat_id = "-1007"
        s.save()
        call = self.apply()
        self.assertEqual(call.call_args.args[1]["chat_id"], "-1007")

    @override_settings(FOUNDING_NOTIFY_EMAIL="", PLATFORM_OWNER_EMAIL="")
    def test_nothing_configured_still_saves(self):
        with override_settings(TELEGRAM_BOT_TOKEN="", TELEGRAM_CHAT_ID=""):
            with mock.patch("urllib.request.urlopen") as urlopen:
                response = self.client.post(reverse("founding:apply"), valid_data())
        self.assertEqual(response.status_code, 302)
        urlopen.assert_not_called()
        self.assertEqual([m.to for m in mail.outbox], [["ada@example.com"]])

    def test_a_mail_failure_does_not_lose_the_application(self):
        with mock.patch("django.core.mail.EmailMultiAlternatives.send", side_effect=OSError), \
                self.assertLogs("apps.founding.notify", "ERROR"):
            self.apply()
        self.assertEqual(PioneerApplication.objects.count(), 1)

    def test_a_telegram_failure_is_swallowed(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError), \
                self.assertLogs("apps.founding.notify", "ERROR") as logs:
            response = self.client.post(reverse("founding:apply"), valid_data())
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("123:abc", "\n".join(logs.output))  # the token never reaches the log
