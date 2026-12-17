from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from .matching import record_alert
from .models import Status
from .testing import make_application
from .tests_matching import GTB


@override_settings(TELEGRAM_BOT_TOKEN="123:abc", TELEGRAM_CHAT_ID="42", TELEGRAM_WEBHOOK_SECRET="s3cret")
class TelegramWebhookTests(TestCase):
    url = reverse("founding:telegram")

    def setUp(self):
        with mock.patch("apps.founding.notify.send_telegram", return_value=True):
            self.app = make_application(name="Bright Future Academy")
            self.alert, _ = record_alert(GTB)

    def tap(self, data, secret="s3cret", chat=42):
        update = {"callback_query": {"id": "q1", "data": data, "message": {"message_id": 7, "chat": {"id": chat}, "text": "Is this a slot fee?"}}}
        with mock.patch("apps.founding.views.telegram_call") as call:
            response = self.client.post(self.url, update, content_type="application/json",
                                        headers={"X-Telegram-Bot-Api-Secret-Token": secret})
        return response, call

    def test_confirm(self):
        response, call = self.tap(f"fc:{self.alert.pk}:{self.app.pk}")
        self.assertEqual(response.status_code, 200)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, Status.SLOT_PAID)
        self.assertIn("Confirmed", call.call_args_list[0].args[1]["text"])

    def test_reject(self):
        self.tap(f"fr:{self.alert.pk}:{self.app.pk}")
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, Status.QUOTED)

    def test_wrong_secret_is_refused(self):
        response, _ = self.tap(f"fc:{self.alert.pk}:{self.app.pk}", secret="nope")
        self.assertEqual(response.status_code, 403)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, Status.QUOTED)

    def test_another_chat_is_ignored(self):
        self.tap(f"fc:{self.alert.pk}:{self.app.pk}", chat=99)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, Status.QUOTED)

    @override_settings(TELEGRAM_WEBHOOK_SECRET="")
    def test_off_without_a_secret(self):
        response, _ = self.tap(f"fc:{self.alert.pk}:{self.app.pk}", secret="")
        self.assertEqual(response.status_code, 403)
