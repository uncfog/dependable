"""The go-live lock on parents' payments.

Before go-live parents can pay and get their receipt; the school sees how many
reports wait and their total, never who paid or for which child; adding a
student by hand waits for go-live. Going live shows everything: nothing is lost.
"""

from __future__ import annotations

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.core.roles import Role
from apps.founding.tests_golive import setup_school
from apps.notifications.models import Notification
from apps.parents import services as parent_services
from apps.schools.models import School, SchoolStatus
from apps.students.models import Student

from .models import Payment, PaymentSource, PaymentStatus

User = get_user_model()


class GoLiveLockTests(TestCase):
    def setUp(self):
        self.school, self.owner, _ = setup_school(students=2)
        School.all_objects.filter(pk=self.school.pk).update(bank_verified_at=timezone.now())
        self.school.refresh_from_db()
        self.child = Student.all_objects.filter(school=self.school).order_by("pk").first()
        self.bursar = User.objects.create_user(
            f"bursar{self.school.pk}", password="pw-long-enough-123", role=Role.BURSAR,
            school=self.school, branch=self.child.branch,
        )
        self.report = parent_services.report_transfer(
            school=self.school, shares={self.child.pk: Decimal("45000")},
            amount=Decimal("45000"), part=False, payer_name="Adaeze Nwosu",
        )
        self.payment = self.report.child_payments().get()

    def go_live(self):
        School.all_objects.filter(pk=self.school.pk).update(status=SchoolStatus.ACTIVE)

    def test_parents_can_pay_a_school_in_setup(self):
        self.assertTrue(parent_services.school_takes_parents(self.school))
        self.assertEqual(self.payment.source, PaymentSource.PARENT)
        self.assertEqual(self.payment.status, PaymentStatus.PENDING)

    def test_pending_shows_count_and_total_not_who(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("payments:pending"))
        self.assertContains(response, "1 parent payment")
        self.assertContains(response, "45,000")
        self.assertContains(response, reverse("founding:go_live"))
        self.assertNotContains(response, self.child.first_name)
        self.assertNotContains(response, "Adaeze")

    def test_only_the_owner_gets_the_go_live_button(self):
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("payments:pending"))
        self.assertContains(response, "1 parent payment")
        self.assertContains(response, "Not live yet")
        self.assertNotContains(response, reverse("founding:go_live"))

    def test_the_payment_itself_is_not_found(self):
        self.client.force_login(self.owner)
        for name in ("payments:payment_detail", "payments:receipt"):
            response = self.client.get(reverse(name, args=[self.payment.pk]))
            self.assertEqual(response.status_code, 404, name)

    def test_student_profile_and_payment_list_leave_it_out(self):
        self.client.force_login(self.owner)
        profile = self.client.get(self.child.get_absolute_url())
        self.assertNotContains(profile, "Adaeze")
        self.assertNotContains(profile, reverse("payments:payment_detail", args=[self.payment.pk]))
        listing = self.client.get(reverse("payments:index") + "?term=all")
        self.assertNotContains(listing, "Adaeze")

    def test_home_shows_a_locked_card(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("core:dashboard"), follow=True)
        self.assertContains(response, "1 parent payment")
        self.assertContains(response, "Go live to see")
        self.assertNotContains(response, "Adaeze")

    def test_notification_names_nobody(self):
        from apps.notifications.models import Kind

        notes = Notification.objects.filter(recipient=self.owner, kind=Kind.PAYMENT_WAITING)
        self.assertTrue(notes.exists())
        for note in notes:
            self.assertNotIn(self.child.first_name, note.title + note.body)
            self.assertNotIn("Adaeze", note.title + note.body)
            self.assertEqual(note.url, reverse("founding:go_live"))

    def test_going_live_shows_everything(self):
        self.go_live()
        self.client.force_login(self.owner)
        response = self.client.get(reverse("payments:pending"))
        self.assertContains(response, self.child.first_name)
        self.assertNotContains(response, "Not live yet")
        detail = self.client.get(reverse("payments:payment_detail", args=[self.payment.pk]))
        self.assertEqual(detail.status_code, 200)

    def test_platform_staff_still_see_it(self):
        self.assertTrue(Payment.all_objects.filter(pk=self.payment.pk).exists())


class AddStudentLockTests(TestCase):
    def setUp(self):
        self.school, self.owner, _ = setup_school(students=1)

    def test_adding_by_hand_waits_for_go_live(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("students:student_create"))
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "Opens when you go live", status_code=403)
        self.assertContains(response, reverse("students:student_import"), status_code=403)
        response = self.client.post(reverse("students:student_create"), {"first_name": "New"})
        self.assertEqual(response.status_code, 403)

    def test_recording_waits_for_go_live(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("payments:record"))
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "Opens when you go live", status_code=403)

    def test_import_stays_open(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("students:student_import")).status_code, 200)

    def test_open_after_go_live(self):
        School.all_objects.filter(pk=self.school.pk).update(status=SchoolStatus.ACTIVE)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("students:student_create")).status_code, 200)
