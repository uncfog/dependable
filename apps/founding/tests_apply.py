from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import config
from .forms import PioneerApplicationForm
from .models import PioneerApplication, PioneerSettings, Status
from .tokens import make_token, quote_path
from .testing import make_application, close_group


def valid_data(**overrides):
    data = {
        "school_name": "Bright Future School",
        "state": "Lagos",
        "city": "Lagos|Eti-Osa",
        "contact_name": "Ada Obi",
        "phone": "0803 123 4567",
        "email": "ada@example.com",
        "number_of_students": "200",
        "average_fee_per_student": "50000",
        "terms_per_year": "3",
        "how_they_collect_fees": "transfer",
        "biggest_problem": "Chasing parents who say they paid.",
        "paying_account_name": "Bright Future Schools Ltd",
    }
    data.update(overrides)
    return data


class FormTests(TestCase):
    def test_valid(self):
        form = PioneerApplicationForm(valid_data())
        self.assertTrue(form.is_valid(), form.errors)

    def test_no_account_fields(self):
        for name in ("password", "password1", "username", "reference", "reference_code"):
            self.assertNotIn(name, PioneerApplicationForm().fields)

    def test_optional_fields(self):
        form = PioneerApplicationForm(valid_data(email="", biggest_problem="", paying_account_name=""))
        self.assertTrue(form.is_valid(), form.errors)

    def test_phone_is_required_and_checked(self):
        for phone in ("", "12345", "0803-ABC-1234", "080312345678901234"):
            with self.subTest(phone=phone):
                self.assertIn("phone", PioneerApplicationForm(valid_data(phone=phone)).errors)
        for phone in ("08031234567", "+234 803 123 4567", "(0803) 123-4567"):
            with self.subTest(phone=phone):
                self.assertTrue(PioneerApplicationForm(valid_data(phone=phone)).is_valid())

    def test_number_ranges(self):
        for field, value in (
            ("number_of_students", "0"), ("number_of_students", str(config.MAX_STUDENTS + 1)),
            ("number_of_students", "abc"), ("number_of_students", "12.5"),
            ("average_fee_per_student", "50"), ("average_fee_per_student", str(config.MAX_AVERAGE_FEE + 1)),
            ("terms_per_year", "0"), ("terms_per_year", "5"),
        ):
            with self.subTest(field=field, value=value):
                self.assertIn(field, PioneerApplicationForm(valid_data(**{field: value})).errors)

    def test_blank_answers_are_required(self):
        for field in ("school_name", "state", "city", "contact_name", "how_they_collect_fees"):
            with self.subTest(field=field):
                self.assertIn(field, PioneerApplicationForm(valid_data(**{field: "  "})).errors)

    def test_bad_email(self):
        self.assertIn("email", PioneerApplicationForm(valid_data(email="not-an-email")).errors)


class ApplyPageTests(TestCase):
    """The form, now only the waitlist (the group is closed here), and the quote
    page that schools quoted before the one front door still reach."""

    url = reverse("founding:apply")

    def setUp(self):
        close_group()

    def reopen(self):
        PioneerSettings.objects.update(cohort_closes_on=None)

    def test_page_copy(self):
        response = self.client.get(self.url)
        self.assertContains(response, "Join the Founding School Cohort")
        self.assertContains(response, "Next group opens soon · set up in minutes")
        self.assertContains(response, "Join the waiting list")
        # The owner's own number is no longer printed on public pages (19 Dec).
        self.assertNotContains(response, "0813 551 3401")
        self.assertNotContains(response, "wa.me/")
        self.assertNotContains(response, 'type="password"')

    def test_front_page_button(self):
        self.reopen()
        page = self.client.get(reverse("core:landing"))
        self.assertContains(page, "Join the Founding School Cohort")
        self.assertContains(page, "Only 10 schools this term · set up in minutes")

    def test_submit_joins_the_waitlist(self):
        response = self.client.post(self.url, valid_data())
        app = PioneerApplication.objects.get()
        self.assertRedirects(response, quote_path(app))
        self.assertEqual(app.status, Status.WAITING)

    def test_an_earlier_quote_still_shows(self):
        self.reopen()
        app = make_application(when=timezone.now())
        self.assertEqual(app.status, Status.QUOTED)
        self.assertEqual((app.tier, app.term_price, app.slot_fee), (2, 60_000, 20_000))
        page = self.client.get(quote_path(app))
        for text in (
            "Bright Future School", "₦60,000", "₦20,000", "₦40,000",  # price, slot fee, first-term balance
            "It is credited against your first term.", "Free for the Founding School Cohort",
            "What's included", "Free setup, in minutes",
            app.quote_valid_until.strftime("%-d %B %Y"), "10 of 10",  # places left
            config.REFUND_LINE.replace("'", "&#x27;"),
            "Pay slot fee", "Send proof on WhatsApp",
        ):
            with self.subTest(text=text):
                self.assertContains(page, text)

    def test_no_quote_values_or_personal_data_in_urls(self):
        response = self.client.post(self.url, valid_data())
        app = PioneerApplication.objects.get()
        location = response["Location"]
        for leaked in ("60000", "60,000", "20000", "Bright", "Ada", "0803", "ada@", str(app.pk) + "/", str(app.public_id)):
            self.assertNotIn(leaked, location)
        page = self.client.get(location)
        self.assertEqual(page["Referrer-Policy"], "no-referrer")
        # The WhatsApp proof link, on an earlier quote, carries no name or amount either.
        wa = config.WHATSAPP_PROOF_TEXT
        self.assertNotIn("Bright", wa)
        self.reopen()
        quoted = self.client.get(quote_path(make_application(when=timezone.now())))
        self.assertContains(quoted, "https://wa.me/2348135513401?text=")

    def test_a_forged_or_edited_token_is_a_404(self):
        app = make_application()
        token = make_token(app)
        for bad in ("nonsense", token[:-2] + "xx", str(app.public_id), str(app.pk)):
            with self.subTest(bad=bad):
                self.assertEqual(self.client.get(reverse("founding:quote", args=[bad])).status_code, 404)

    def test_one_applicant_never_sees_another(self):
        mine = make_application(school_name="Mine Academy", contact_name="Ada Obi")
        make_application(school_name="Other College", contact_name="Tunde Bakare")
        page = self.client.get(quote_path(mine))
        self.assertContains(page, "Mine Academy")
        self.assertNotContains(page, "Other College")
        self.assertNotContains(page, "Tunde")

    def test_invalid_submit_saves_nothing(self):
        response = self.client.post(self.url, valid_data(phone=""))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(PioneerApplication.objects.exists())

    def test_honeypot(self):
        self.client.post(self.url, valid_data(website="spam.example"))
        self.assertFalse(PioneerApplication.objects.exists())

    @override_settings(RATE_LIMITS_ENABLED=True)
    def test_rate_limited(self):
        from .views import APPLY_CLIENT

        APPLY_CLIENT.clear("127.0.0.1")
        for _ in range(APPLY_CLIENT.limit):
            self.client.post(self.url, valid_data())
        response = self.client.post(self.url, valid_data())
        self.assertEqual(response.status_code, 429)
        self.assertEqual(PioneerApplication.objects.count(), APPLY_CLIENT.limit)
        APPLY_CLIENT.clear("127.0.0.1")

    def test_applying_creates_no_school_and_no_user(self):
        from django.contrib.auth import get_user_model

        from apps.schools.models import School

        self.client.post(self.url, valid_data())
        self.assertEqual(School.all_objects.count(), 0)
        self.assertEqual(get_user_model().objects.count(), 0)

    def test_bank_details_from_pioneer_settings(self):
        s = PioneerSettings.load()
        s.bank_name, s.account_number, s.account_name = "Test Bank", "0011223344", "SchoolCord Ltd"
        s.save()
        self.reopen()
        page = self.client.get(quote_path(make_application(when=timezone.now())))
        self.assertContains(page, "Test Bank")
        self.assertContains(page, "0011223344")
        self.assertContains(page, "SchoolCord Ltd")

    @override_settings(BILLING_BANK_NAME="", BILLING_ACCOUNT_NUMBER="", BILLING_ACCOUNT_NAME="")
    def test_without_bank_details_says_whatsapp(self):
        self.reopen()
        page = self.client.get(quote_path(make_application(when=timezone.now())))
        self.assertContains(page, "We'll send you the account details on WhatsApp.")


class ExpiredQuoteTests(TestCase):
    def test_expired_page_and_fresh_quote(self):
        app = make_application(when=timezone.now() - timedelta(days=8))
        url = quote_path(app)
        page = self.client.get(url)
        self.assertContains(page, "This quote has expired")
        self.assertContains(page, "Get a fresh quote")
        self.assertNotContains(page, "Pay slot fee")
        app.refresh_from_db()
        self.assertEqual(app.status, Status.EXPIRED)

        with mock.patch("apps.founding.notify.send_telegram", return_value=True):
            response = self.client.post(url, {"action": "refresh"})
        self.assertRedirects(response, url)
        app.refresh_from_db()
        self.assertEqual(app.status, Status.QUOTED)
        self.assertGreater(app.quote_valid_until, timezone.now() + timedelta(days=6))
        self.assertContains(self.client.get(url), "Pay slot fee")

    def test_refresh_does_nothing_to_a_live_quote(self):
        app = make_application(when=timezone.now())
        until = app.quote_valid_until
        self.client.post(quote_path(app), {"action": "refresh"})
        app.refresh_from_db()
        self.assertEqual(app.quote_valid_until, until)


class WaitingListTests(TestCase):
    def test_no_places_left_saves_as_waiting(self):
        s = PioneerSettings.load()
        s.total_places = 1
        s.save()
        make_application(status=Status.ONBOARDED)
        page = self.client.get(reverse("founding:apply"))
        self.assertContains(page, "Next group opens soon · set up in minutes")
        response = self.client.post(reverse("founding:apply"), valid_data())
        app = PioneerApplication.objects.latest("pk")
        self.assertEqual(app.status, Status.WAITING)
        quote = self.client.get(response["Location"])
        self.assertContains(quote, "You're on the waiting list")
        self.assertNotContains(quote, "Pay slot fee")


class StateCityTests(TestCase):
    def setUp(self):
        close_group()

    def test_the_pickers_write_city_and_state(self):
        form = PioneerApplicationForm(valid_data())
        self.assertTrue(form.is_valid(), form.errors)
        app = form.save()
        self.assertEqual((app.state, app.city, app.location), ("Lagos", "Eti-Osa", "Eti-Osa, Lagos State"))

    def test_other_takes_a_typed_town(self):
        form = PioneerApplicationForm(valid_data(state="Delta", city="__other__", city_other="  Effurun "))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().location, "Effurun, Delta State")
        form = PioneerApplicationForm(valid_data(state="Delta", city="__other__", city_other=""))
        self.assertIn("city_other", form.errors)

    def test_a_city_from_another_state_is_refused(self):
        form = PioneerApplicationForm(valid_data(state="Delta", city="Lagos|Ikeja"))
        self.assertIn("city", form.errors)

    def test_fct(self):
        form = PioneerApplicationForm(valid_data(state="FCT", city="FCT|Bwari"))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().location, "Bwari, FCT")

    def test_the_list_is_all_of_nigeria(self):
        from apps.core.ng_places import states

        table = states()
        self.assertEqual(len(table), 37)
        self.assertEqual(sum(len(v) for v in table.values()), 774)
        self.assertEqual((len(table["Lagos"]), len(table["Delta"]), len(table["Kano"])), (20, 25, 44))

    def test_the_page_shows_both_pickers(self):
        page = self.client.get(reverse("founding:apply"))
        self.assertContains(page, "data-state-picker")
        self.assertContains(page, "data-city-picker")
        self.assertContains(page, '<option value="__other__">Other</option>')
