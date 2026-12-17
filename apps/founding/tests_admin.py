from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import BankAlert, Status
from .places import places_left
from .testing import make_application
from .tests_matching import GTB


class AdminActionTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_superuser("root", "root@example.com", "pw-long-enough-123")
        self.client.force_login(user)
        self.app = make_application()
        self.url = reverse("admin:founding_foundingapplication_changelist")

    def act(self, action, note="Paid in cash at the office"):
        data = {"action": action, "_selected_action": [self.app.pk]}
        page = self.client.post(self.url, data)
        self.assertContains(page, "Note")  # asks for the note first
        self.client.post(self.url, {**data, "confirm": "yes", "note": note})
        self.app.refresh_from_db()

    def test_mark_paid_refunded_onboarded(self):
        self.act("mark_paid")
        self.assertEqual(self.app.status, Status.SLOT_PAID)
        self.assertIn("Paid in cash at the office", self.app.admin_note)
        self.assertEqual(places_left(), 9)

        self.act("mark_refunded", "Could not onboard")
        self.assertEqual(self.app.status, Status.REFUNDED)
        self.assertIsNotNone(self.app.refunded_at)
        self.assertEqual(places_left(), 10)

        self.act("mark_onboarded", "")
        self.assertEqual(self.app.status, Status.ONBOARDED)
        self.assertEqual(self.app.admin_note.count("\n"), 2)

    def test_pasting_an_alert_reads_and_matches_it(self):
        with mock.patch("apps.founding.notify.send_telegram", return_value=True):
            self.client.post(reverse("admin:founding_bankalert_add"), {"raw_text": GTB})
            self.client.post(reverse("admin:founding_bankalert_add"), {"raw_text": GTB})
        self.assertEqual(BankAlert.objects.count(), 1)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, Status.SLOT_PAID)
