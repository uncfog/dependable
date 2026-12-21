import re
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.schools.models import School

from .approval import ApprovalError, approve
from .models import BankAlert, GoLiveStatus, PioneerApplication, Status
from .places import places_left
from .testing import make_application
from .tests_matching import GTB, waiting_school

User = get_user_model()


@override_settings(PUBLIC_BASE_URL="https://www.theschoolcord.com")
class AdminActionTests(TestCase):
    def setUp(self):
        self.root = User.objects.create_superuser("root", "root@example.com", "pw-long-enough-123")
        self.client.force_login(self.root)
        self.app = make_application(when=timezone.now())
        self.url = reverse("admin:founding_pioneerapplication_changelist")

    def act(self, action, note="Paid in cash at the office", **extra):
        data = {"action": action, "_selected_action": [self.app.pk]}
        page = self.client.post(self.url, data)
        self.assertContains(page, "Note")  # asks for the note first
        response = self.client.post(self.url, {**data, "confirm": "yes", "note": note, **extra}, follow=True)
        self.app.refresh_from_db()
        return response

    def test_list_filters_by_status(self):
        page = self.client.get(self.url + "?status__exact=quoted")
        self.assertContains(page, "Bright Future School")
        self.assertNotContains(self.client.get(self.url + "?status__exact=declined"), "Bright Future School")
        self.assertContains(page, "Founding School Cohort places left: 15")

    def test_no_add_button(self):
        self.assertEqual(self.client.get(reverse("admin:founding_pioneerapplication_add")).status_code, 403)

    def test_mark_paid_then_approve_creates_the_school(self):
        self.act("mark_paid")
        self.assertEqual(self.app.status, Status.SLOT_PAID)
        self.assertIn("Paid in cash at the office", self.app.admin_note)
        self.assertEqual(places_left(), 14)  # paying takes the place; approval doesn't take another

        self.act("approve_application", "Setup call booked")
        self.assertEqual(self.app.status, Status.ONBOARDED)
        self.assertEqual(School.all_objects.count(), 1)
        school = School.all_objects.get()
        self.assertEqual(self.app.school, school)
        self.assertEqual(school.name, "Bright Future School")
        branch = school.branches.get()
        self.assertEqual(branch.city, self.app.city)
        owner = User.objects.get(email="ada@example.com")
        self.assertEqual((owner.school, owner.role, owner.first_name, owner.last_name),
                         (school, "school_owner", "Ada", "Obi"))
        self.assertEqual(places_left(), 14)
        self.assertIsNotNone(self.app.approved_at)
        self.assertIsNotNone(self.app.onboarded_at)

        welcome = next(m for m in mail.outbox if m.to == ["ada@example.com"] and "Welcome" in m.subject)
        self.assertIn("Choose your password", welcome.alternatives[0][0])
        self.assertIn("/accounts/reset/", welcome.body)

    def test_approving_twice_makes_one_school(self):
        self.act("mark_paid")
        self.act("approve_application", "")
        response = self.act("approve_application", "")
        self.assertContains(response, "already approved")
        self.assertEqual(School.all_objects.count(), 1)
        self.assertEqual(User.objects.filter(email="ada@example.com").count(), 1)

    def test_approve_needs_slot_paid(self):
        response = self.act("approve_application", "")
        self.assertContains(response, "mark the slot fee paid before approving")
        self.assertEqual(School.all_objects.count(), 0)
        self.assertEqual(self.app.status, Status.QUOTED)

    def test_approve_without_email_asks_for_one(self):
        PioneerApplication.objects.filter(pk=self.app.pk).update(email="", status=Status.SLOT_PAID)
        response = self.act("approve_application", "")
        self.assertContains(response, "gave no email")
        self.assertEqual(School.all_objects.count(), 0)
        self.act("approve_application", "", email="office@brightfuture.example")
        self.assertEqual(self.app.status, Status.ONBOARDED)
        self.assertTrue(User.objects.filter(email="office@brightfuture.example", school=self.app.school).exists())

    def test_email_already_in_use_creates_nothing(self):
        User.objects.create_user("someone", "ada@example.com", "pw-long-enough-123")
        PioneerApplication.objects.filter(pk=self.app.pk).update(status=Status.SLOT_PAID)
        response = self.act("approve_application", "")
        self.assertContains(response, "already exists")
        self.assertEqual(School.all_objects.count(), 0)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, Status.SLOT_PAID)

    def test_paying_with_no_places_left_goes_to_the_waiting_list(self):
        for _ in range(15):
            make_application(status=Status.ONBOARDED)
        self.act("mark_paid")
        self.assertEqual(self.app.status, Status.WAITING)
        self.assertIn("refund due in full", self.app.admin_note)
        with self.assertRaisesMessage(ApprovalError, "mark the slot fee paid"):
            approve(self.app.pk)
        self.assertEqual(School.all_objects.count(), 0)

    def test_decline_and_refund(self):
        self.act("mark_paid")
        self.act("decline", "Couldn't onboard this term")
        self.assertEqual(self.app.status, Status.DECLINED)
        self.assertIn("slot fee to refund", self.app.admin_note)
        self.act("mark_refunded", "Returned by transfer")
        self.assertIsNotNone(self.app.refunded_at)

    def test_extend_quote(self):
        PioneerApplication.objects.filter(pk=self.app.pk).update(
            status=Status.EXPIRED, quote_valid_until=timezone.now() - timedelta(days=1),
        )
        self.act("extend", "Asked for more time")
        self.assertEqual(self.app.status, Status.QUOTED)
        self.assertGreater(self.app.quote_valid_until, timezone.now() + timedelta(days=6))

    def test_list_marks_stale_quotes_expired(self):
        PioneerApplication.objects.filter(pk=self.app.pk).update(quote_valid_until=timezone.now() - timedelta(days=1))
        self.client.get(self.url)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, Status.EXPIRED)

    def test_pasting_an_alert_reads_and_matches_it(self):
        go_live = waiting_school()  # saw its ₦20,000 pass on 16 Dec, the alert is 17 Dec
        with mock.patch("apps.founding.notify.send_telegram", return_value=True):
            self.client.post(reverse("admin:founding_bankalert_add"), {"raw_text": GTB})
            self.client.post(reverse("admin:founding_bankalert_add"), {"raw_text": GTB})
        self.assertEqual(BankAlert.objects.count(), 1)
        go_live.refresh_from_db()
        self.assertEqual(go_live.status, GoLiveStatus.LIVE)

    def test_settings_and_tiers_are_editable(self):
        page = self.client.get(reverse("admin:founding_pioneersettings_changelist"), follow=True)
        self.assertContains(page, "Founding School Cohort places")
        self.assertContains(page, "WhatsApp number")
        self.assertContains(self.client.get(reverse("admin:founding_pricingtier_changelist")), "₦10M to ₦30M")


@override_settings(PUBLIC_BASE_URL="https://www.theschoolcord.com")
class NoLoginUntilApprovedTests(TestCase):
    def login(self, email, password):
        return self.client.post(reverse("login"), {"username": email, "password": password})

    def test_an_application_cannot_log_in(self):
        app = make_application(status=Status.SLOT_PAID)
        self.assertFalse(User.objects.filter(email__iexact=app.email).exists())
        for password in ("", "password", app.phone, str(app.public_id)):
            self.login(app.email, password)
            self.assertNotIn("_auth_user_id", self.client.session)

    def test_the_approved_admin_logs_in_after_choosing_a_password(self):
        app = make_application(status=Status.SLOT_PAID)
        approve(app.pk)
        welcome = next(m for m in mail.outbox if "Welcome" in m.subject)
        link = re.search(r"https://www\.theschoolcord\.com(/accounts/reset/\S+/)", welcome.body).group(1)
        response = self.client.get(link, follow=True)
        self.assertEqual(response.status_code, 200)
        form_url = response.redirect_chain[-1][0] if response.redirect_chain else link
        new = "a-New-strong-pass-9481"
        self.client.post(form_url, {"new_password1": new, "new_password2": new})
        self.client.logout()
        self.login("ada@example.com", new)
        self.assertIn("_auth_user_id", self.client.session)
        user = User.objects.get(pk=self.client.session["_auth_user_id"])
        self.assertEqual(user.school, PioneerApplication.objects.get(pk=app.pk).school)
