"""Public signup is closed by default: a new school applies and is approved.

No public route may create a School or a user. /signup/ used to do both; with
PUBLIC_SIGNUP_ENABLED unset it redirects to the Pioneer application and saves
nothing, whatever is posted to it.
"""

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.schools.models import School

POST = {
    "email": "owner@example.com", "accept_terms": "on", "school_name": "Sneaky Academy",
    "full_name": "Sneaky Owner", "town": "Lagos", "student_band": "lt100",
    "password": "a-Very-strong-pass-8812", "password_confirm": "a-Very-strong-pass-8812",
}


class SignupClosedTests(TestCase):
    def test_default_is_closed(self):
        from django.conf import settings

        self.assertFalse(settings.PUBLIC_SIGNUP_ENABLED)

    @override_settings(PUBLIC_SIGNUP_ENABLED=False)
    def test_get_redirects_to_the_application(self):
        self.assertRedirects(self.client.get(reverse("core:signup")), reverse("founding:apply"))

    @override_settings(PUBLIC_SIGNUP_ENABLED=False)
    def test_post_creates_nothing(self):
        response = self.client.post(reverse("core:signup"), POST)
        self.assertRedirects(response, reverse("founding:apply"))
        self.assertEqual(School.all_objects.count(), 0)
        self.assertEqual(get_user_model().objects.count(), 0)

    @override_settings(PUBLIC_SIGNUP_ENABLED=True)
    def test_can_be_switched_back_on(self):
        self.assertEqual(self.client.get(reverse("core:signup")).status_code, 200)

    @override_settings(PUBLIC_SIGNUP_ENABLED=False)
    def test_closed_signup_is_not_advertised(self):
        self.assertNotIn("/signup/", self.client.get("/sitemap.xml").content.decode())
        self.assertNotIn("Allow: /signup/", self.client.get("/robots.txt").content.decode())
