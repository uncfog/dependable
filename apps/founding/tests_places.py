from django.test import TestCase
from django.urls import reverse

from . import config
from .models import FoundingApplication, Status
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

    def test_counter_counts_paid_and_onboarded_not_refunded(self):
        self.assertEqual(places_left(), 10)
        a = make_application()
        a.status = Status.SLOT_PAID
        a.save()
        b = make_application()
        b.status = Status.ONBOARDED
        b.save()
        make_application()  # quoted: holds nothing
        self.assertEqual(places_left(), 8)
        a.status = Status.REFUNDED
        a.save()
        self.assertEqual(places_left(), 9)

    def test_never_below_zero(self):
        for _ in range(config.TOTAL_PLACES + 1):
            app = make_application()
            app.status = Status.SLOT_PAID
            app.save()
        self.assertEqual(places_left(), 0)

    def test_full_turns_the_form_into_the_waitlist(self):
        for _ in range(config.TOTAL_PLACES):
            app = make_application()
            app.status = Status.SLOT_PAID
            app.save()
        page = self.client.get(reverse("founding:apply"))
        self.assertContains(page, "Next group opens soon · setup done for you")
        self.assertContains(page, "Join the waitlist")
        from .tests_apply import valid_data

        response = self.client.post(reverse("founding:apply"), valid_data())
        app = FoundingApplication.objects.latest("pk")
        self.assertTrue(app.waitlist)
        thanks = self.client.get(response["Location"])
        self.assertContains(thanks, "You're on the waitlist")
        self.assertNotContains(thanks, "To reserve your place")

    def test_two_left_on_the_form(self):
        for _ in range(8):
            app = make_application()
            app.status = Status.SLOT_PAID
            app.save()
        self.assertContains(self.client.get(reverse("founding:apply")), "Last 2 places · setup done for you")
