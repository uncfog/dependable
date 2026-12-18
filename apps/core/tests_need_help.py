"""Help and support: only in account settings, with live chat, WhatsApp and email."""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from apps.core.roles import Role
from apps.core.support import support_number, whatsapp_digits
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

    def test_no_help_button_on_public_pages(self):
        for name in ("core:landing", "pricing", "parents:find_school", "core:signup", "leads:add_school"):
            with self.subTest(page=name):
                page = self.client.get(reverse(name))
                self.assertNotContains(page, "Need help?")
                self.assertNotContains(page, "sc-needhelp")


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
        self.assertContains(page, "Always open")
        self.assertContains(page, "Riverbank%20Academy")
        self.assertContains(page, "hello@theschoolcord.com")
        self.assertContains(page, 'href="mailto:hello@theschoolcord.com?subject=Help%3A%20Riverbank%20Academy"')
        self.assertNotContains(page, "Live chat")  # no chat link set yet
        self.assertNotContains(page, 'value="support"')

    def test_live_chat_shows_once_set(self):
        PioneerSettings.objects.filter(pk=PioneerSettings.load().pk).update(
            live_chat_url="https://tawk.to/chat/abc123/default",
        )
        self.client.force_login(self.bursar)
        page = self.client.get(reverse("accounts:settings"))
        self.assertContains(page, "Live chat")
        self.assertContains(page, 'href="https://tawk.to/chat/abc123/default" target="_blank"')

    def test_others_cannot_change_the_number(self):
        self.client.force_login(self.bursar)
        self.client.post(reverse("accounts:settings"), {"form": "support", "number": "08000000001"})
        self.assertEqual(support_number(), "2348135513401")

    def test_platform_owner_sets_the_number(self):
        self.client.force_login(self.platform)
        page = self.client.get(reverse("accounts:settings"))
        self.assertContains(page, 'value="support"')
        response = self.client.post(reverse("accounts:settings"), {
            "form": "support", "number": "0800 000 0001", "email": "help@example.com",
            "chat_url": "https://tawk.to/chat/abc123/default",
        })
        self.assertRedirects(response, reverse("accounts:settings"))
        self.assertEqual(support_number(), "2348000000001")
        s = PioneerSettings.load()
        self.assertEqual((s.support_email, s.live_chat_url), ("help@example.com", "https://tawk.to/chat/abc123/default"))
        bad = self.client.post(reverse("accounts:settings"), {"form": "support", "number": "nope", "email": "x@y.z"})
        self.assertContains(bad, "Enter a phone number")
