from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import EventKind, FoundingEvent
from .tests_apply import valid_data


from .testing import close_group


class TrackingTests(TestCase):
    def setUp(self):
        close_group()

    def counts(self):
        counts = {k: FoundingEvent.objects.filter(kind=k).count() for k in EventKind.values}
        return {k: n for k, n in counts.items() if n}

    def test_views_and_submissions_are_counted(self):
        self.client.get(reverse("founding:apply"))
        self.client.get(reverse("founding:apply"))
        self.client.get(reverse("pricing"))
        self.client.post(reverse("founding:apply"), valid_data())
        self.client.post(reverse("founding:apply"), valid_data(phone=""))  # invalid: not counted
        self.assertEqual(self.counts(), {"form_view": 2, "submit": 1, "pricing_view": 1, "waitlist_joined": 1})

    def test_admin_shows_the_conversion(self):
        for _ in range(4):
            self.client.get(reverse("founding:apply"))
        self.client.post(reverse("founding:apply"), valid_data())
        user = get_user_model().objects.create_superuser("root", "root@example.com", "pw-long-enough-123")
        self.client.force_login(user)
        page = self.client.get(reverse("admin:founding_foundingevent_changelist"))
        self.assertContains(page, "Form views: 4 · Submissions: 1 · Conversion: 25%")
