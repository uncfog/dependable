"""Need help: the top-bar button, the Help and support card, and where each goes."""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from apps.core.roles import Role
from apps.core.support import help_url, support_number, whatsapp_digits
from apps.founding.models import PioneerSettings
from apps.schools.models import Branch, School

User = get_user_model()
PW = "violet-harbour-lantern-92"


class DigitsTests(SimpleTestCase):
    def test_numbers(self):
        self.assertEqual(whatsapp_digits("0803 123 4567"), "2348031234567")
        self.assertEqual(whatsapp_digits("+234 803 123 4567"), "2348031234567")
        self.assertEqual(whatsapp_digits("call me"), "")


class WhereHelpGoesTests(TestCase):
    def test_default_and_saved_number(self):
        self.assertEqual(support_number(), "2348135513401")
        s = PioneerSettings.load()
        s.support_whatsapp_number = "2348000000001"
        s.save()
        self.assertEqual(support_number(), "2348000000001")
        self.assertTrue(help_url().startswith("https://wa.me/2348000000001?text="))

    def test_a_known_school_gets_the_help(self):
        school = School.all_objects.create(name="Grace Academy", contact_phone="0803 123 4567")
        self.assertTrue(help_url(school).startswith("https://wa.me/2348031234567?text=Hello%20Grace%20Academy"))

    def test_a_school_with_no_phone_falls_back_to_support(self):
        school = School.all_objects.create(name="Grace Academy")
        self.assertTrue(help_url(school).startswith("https://wa.me/2348135513401"))

    def test_public_pages_show_need_help_not_the_circle(self):
        for name in ("core:landing", "founding:apply", "pricing", "parents:find_school"):
            with self.subTest(page=name):
                page = self.client.get(reverse(name))
                self.assertContains(page, ">Need help?</a>")
                self.assertNotContains(page, "sc-chat")


class SettingsHelpCardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.school = School.all_objects.create(name="Riverbank Academy")
        cls.branch = Branch.all_objects.create(school=cls.school, name="Main Campus")
        cls.platform = User.objects.create_user(
            "platform", email="p@x.test", password=PW, role=Role.PLATFORM_OWNER, is_staff=True, is_superuser=True,
        )
        cls.bursar = User.objects.create_user(
            "bursar", email="b@x.test", password=PW, role=Role.BURSAR, school=cls.school, branch=cls.branch,
        )

    def test_every_role_sees_help_read_only(self):
        self.client.force_login(self.bursar)
        page = self.client.get(reverse("accounts:settings"))
        self.assertContains(page, "Help and support")
        self.assertContains(page, "0813 551 3401")
        self.assertContains(page, "always open")
        self.assertContains(page, "Riverbank%20Academy")
        self.assertNotContains(page, 'value="support"')

    def test_others_cannot_change_the_number(self):
        self.client.force_login(self.bursar)
        self.client.post(reverse("accounts:settings"), {"form": "support", "number": "08000000001"})
        self.assertEqual(support_number(), "2348135513401")

    def test_platform_owner_sets_the_number(self):
        self.client.force_login(self.platform)
        page = self.client.get(reverse("accounts:settings"))
        self.assertContains(page, 'value="support"')
        response = self.client.post(reverse("accounts:settings"), {"form": "support", "number": "0800 000 0001"})
        self.assertRedirects(response, reverse("accounts:settings"))
        self.assertEqual(support_number(), "2348000000001")
        bad = self.client.post(reverse("accounts:settings"), {"form": "support", "number": "nope"})
        self.assertContains(bad, "Enter a phone number")
