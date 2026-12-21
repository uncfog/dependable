from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from .matching import record_alert
from .models import GoLiveStatus
from .tests_matching import GTB, waiting_school


@override_settings(TELEGRAM_BOT_TOKEN="123:abc", TELEGRAM_CHAT_ID="42", TELEGRAM_WEBHOOK_SECRET="s3cret")
class TelegramWebhookTests(TestCase):
    url = reverse("founding:telegram")

    def setUp(self):
        with mock.patch("apps.founding.notify.send_telegram", return_value=True):
            self.go_live = waiting_school(name="Bright Future Academy", school_name="Sunrise College")
            self.alert, _ = record_alert(GTB)

    def tap(self, data, secret="s3cret", chat=42):
        update = {"callback_query": {"id": "q1", "data": data, "message": {"message_id": 7, "chat": {"id": chat}, "text": "Is this a go-live payment?"}}}
        with mock.patch("apps.founding.views.telegram_call") as call:
            response = self.client.post(self.url, update, content_type="application/json",
                                        headers={"X-Telegram-Bot-Api-Secret-Token": secret})
        return response, call

    def test_confirm(self):
        response, call = self.tap(f"gc:{self.alert.pk}:{self.go_live.pk}")
        self.assertEqual(response.status_code, 200)
        self.go_live.refresh_from_db()
        self.assertEqual(self.go_live.status, GoLiveStatus.LIVE)
        self.assertIn("Confirmed", call.call_args_list[0].args[1]["text"])

    def test_reject(self):
        self.tap(f"gr:{self.alert.pk}:{self.go_live.pk}")
        self.go_live.refresh_from_db()
        self.assertEqual(self.go_live.status, GoLiveStatus.SETUP)

    def test_wrong_secret_is_refused(self):
        response, _ = self.tap(f"gc:{self.alert.pk}:{self.go_live.pk}", secret="nope")
        self.assertEqual(response.status_code, 403)
        self.go_live.refresh_from_db()
        self.assertEqual(self.go_live.status, GoLiveStatus.SETUP)

    def test_another_chat_is_ignored(self):
        self.tap(f"gc:{self.alert.pk}:{self.go_live.pk}", chat=99)
        self.go_live.refresh_from_db()
        self.assertEqual(self.go_live.status, GoLiveStatus.SETUP)

    def test_undo_an_automatic_match(self):
        from .models import AlertStatus, BankAlert

        BankAlert.objects.all().delete()
        self.go_live.delete()
        with mock.patch("apps.founding.notify.send_telegram", return_value=True):
            go_live = waiting_school()
            alert, _ = record_alert(GTB)
        self.assertEqual(alert.status, AlertStatus.MATCHED)
        self.tap(f"lu:{alert.pk}:{go_live.pk}")
        go_live.refresh_from_db()
        self.assertEqual(go_live.status, GoLiveStatus.SETUP)
        self.assertEqual(BankAlert.objects.get(pk=alert.pk).status, AlertStatus.REJECTED)

    @override_settings(TELEGRAM_WEBHOOK_SECRET="")
    def test_off_without_a_secret(self):
        response, _ = self.tap(f"gc:{self.alert.pk}:{self.go_live.pk}", secret="")
        self.assertEqual(response.status_code, 403)
