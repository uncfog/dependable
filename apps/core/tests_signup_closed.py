"""Sign-up is the one front door, and it closes only when the group does.

"Join the Founding School Cohort" leads to /signup/. Full, or past the group's close date,
/signup/ sends visitors to the waitlist on /founding/ and saves nothing.
"""

from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.founding.models import PioneerSettings
from apps.schools.models import School

from .tests_auth import signup_post


class SignupOpenTests(TestCase):
    def test_signup_is_open(self):
        self.assertEqual(self.client.get(reverse("core:signup")).status_code, 200)

    def test_signup_is_advertised(self):
        self.assertIn("/signup/", self.client.get("/sitemap.xml").content.decode())


class SignupClosedWithTheGroupTests(TestCase):
    def setUp(self):
        s = PioneerSettings.load()
        s.cohort_closes_on = date(2026, 1, 1)
        s.save()

    def test_get_goes_to_the_waitlist(self):
        self.assertRedirects(self.client.get(reverse("core:signup")), reverse("founding:apply"))

    def test_post_creates_nothing(self):
        response = self.client.post(reverse("core:signup"), signup_post())
        self.assertRedirects(response, reverse("founding:apply"))
        self.assertEqual(School.all_objects.count(), 0)
        self.assertEqual(get_user_model().objects.count(), 0)
