from django.test import TestCase
from django.urls import reverse

from .models import PioneerSettings, Status
from .places import button, places_left
from .testing import make_application


class PlacesTests(TestCase):
    def test_button_lines(self):
        cases = {
            10: ("Join the Pioneers", "Only 10 schools this term · setup done for you"),
            9: ("Join the Pioneers", "9 of 10 places left · setup done for you"),
            3: ("Join the Pioneers", "3 of 10 places left · setup done for you"),
            2: ("Join the Pioneers", "Last 2 places · setup done for you"),
            1: ("Join the Pioneers", "1 of 10 places left · setup done for you"),
            0: ("Join the waitlist", "Next group opens soon · setup done for you"),
        }
        for left, (label, line) in cases.items():
            with self.subTest(left=left):
                self.assertEqual((button(left)["label"], button(left)["line"]), (label, line))

    def test_paying_takes_a_place(self):
        self.assertEqual(places_left(), 10)
        for status in (Status.NEW, Status.QUOTED, Status.WAITING, Status.DECLINED, Status.EXPIRED):
            make_application(status=status)
        self.assertEqual(places_left(), 10)
        make_application(status=Status.SLOT_PAID)
        make_application(status=Status.APPROVED)
        make_application(status=Status.ONBOARDED)
        self.assertEqual(places_left(), 7)

    def test_total_is_configurable(self):
        s = PioneerSettings.load()
        s.total_places = 15
        s.save()
        self.assertEqual(places_left(), 15)
        self.assertContains(self.client.get(reverse("founding:apply")), "Only 15 schools this term")

    def test_never_below_zero(self):
        for _ in range(11):
            make_application(status=Status.ONBOARDED)
        self.assertEqual(places_left(), 0)

    def test_two_left_on_the_form(self):
        for _ in range(8):
            make_application(status=Status.ONBOARDED)
        self.assertContains(self.client.get(reverse("founding:apply")), "Last 2 places · setup done for you")
