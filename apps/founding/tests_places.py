from django.test import TestCase
from django.urls import reverse

from .models import PioneerSettings, Status
from .places import button, places_left
from .testing import make_application


class PlacesTests(TestCase):
    def test_button_lines(self):
        cases = {
            15: ("Join the Founding School Cohort", "Only 15 schools this term · set up in minutes"),
            9: ("Join the Founding School Cohort", "9 of 15 places left · set up in minutes"),
            3: ("Join the Founding School Cohort", "3 of 15 places left · set up in minutes"),
            2: ("Join the Founding School Cohort", "Last 2 places · set up in minutes"),
            1: ("Join the Founding School Cohort", "1 of 15 places left · set up in minutes"),
            0: ("Join the waitlist", "Next group opens soon · set up in minutes"),
        }
        for left, (label, line) in cases.items():
            with self.subTest(left=left):
                self.assertEqual((button(left)["label"], button(left)["line"]), (label, line))

    def test_paying_takes_a_place(self):
        self.assertEqual(places_left(), 15)
        for status in (Status.NEW, Status.QUOTED, Status.WAITING, Status.DECLINED, Status.EXPIRED):
            make_application(status=status)
        self.assertEqual(places_left(), 15)
        make_application(status=Status.SLOT_PAID)
        make_application(status=Status.APPROVED)
        make_application(status=Status.ONBOARDED)
        self.assertEqual(places_left(), 12)

    def test_total_is_configurable(self):
        s = PioneerSettings.load()
        s.total_places = 12
        s.save()
        self.assertEqual(places_left(), 12)
        self.assertContains(self.client.get(reverse("core:signup")), "Only 12 schools this term")

    def test_never_below_zero(self):
        for _ in range(16):
            make_application(status=Status.ONBOARDED)
        self.assertEqual(places_left(), 0)

    def test_two_left_on_the_form(self):
        for _ in range(13):
            make_application(status=Status.ONBOARDED)
        self.assertContains(self.client.get(reverse("core:signup")), "Last 2 places · set up in minutes")
