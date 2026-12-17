from datetime import timedelta

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import config
from .forms import FoundingApplicationForm
from .models import FoundingApplication, Status


def valid_data(**overrides):
    data = {
        "school_name": "Bright Future School",
        "area": "Lekki, Lagos",
        "contact_name": "Ada Obi",
        "role": "proprietor",
        "whatsapp": "0803 123 4567",
        "email": "ada@example.com",
        "students": "200",
        "average_fee": "50000",
        "parents_pay": "transfer",
        "recorded_how": "paper",
        "parents_owed": "30",
        "fees_handled_by": "bursar",
        "can_do_setup_call": "yes",
        "has_alert_email_access": "no",
        "start_term": config.START_TERMS[0][0],
        "paying_account_name": "Bright Future Schools Ltd",
        "slot_fee_agreed": "on",
    }
    data.update(overrides)
    return data


class FormTests(TestCase):
    def test_valid(self):
        form = FoundingApplicationForm(valid_data())
        self.assertTrue(form.is_valid(), form.errors)
        self.assertIs(form.cleaned_data["can_do_setup_call"], True)
        self.assertIs(form.cleaned_data["has_alert_email_access"], False)
        self.assertEqual(form.cleaned_data["start_term"], config.START_TERMS[0][1])

    def test_phone_is_required_and_checked(self):
        for phone in ("", "12345", "0803-ABC"):
            with self.subTest(phone=phone):
                form = FoundingApplicationForm(valid_data(whatsapp=phone))
                self.assertIn("whatsapp", form.errors)

    def test_number_ranges(self):
        for field, value in (
            ("students", "0"), ("students", str(config.MAX_STUDENTS + 1)),
            ("average_fee", "50"), ("average_fee", str(config.MAX_AVERAGE_FEE + 1)),
            ("parents_owed", "-1"), ("parents_owed", "201"),
        ):
            with self.subTest(field=field, value=value):
                self.assertIn(field, FoundingApplicationForm(valid_data(**{field: value})).errors)

    def test_slot_fee_box_must_be_ticked(self):
        data = valid_data()
        del data["slot_fee_agreed"]
        self.assertIn("slot_fee_agreed", FoundingApplicationForm(data).errors)

    def test_blank_answers_and_yes_no_are_required(self):
        for field in ("school_name", "area", "contact_name", "email", "role",
                      "can_do_setup_call", "start_term", "paying_account_name"):
            with self.subTest(field=field):
                self.assertIn(field, FoundingApplicationForm(valid_data(**{field: "  " if field != "email" else ""})).errors)


class ApplyPageTests(TestCase):
    url = reverse("founding:apply")

    def test_page_copy(self):
        response = self.client.get(self.url)
        self.assertContains(response, "Join the Pioneers")
        self.assertContains(response, "Only 10 schools this term &middot; setup done for you")
        self.assertContains(response, "Prefer to talk? Message us on")
        self.assertContains(response, "0813 551 3401")
        self.assertContains(response, "we set up each school personally")

    def test_submit_saves_a_quote_and_shows_it(self):
        before = timezone.now()
        response = self.client.post(self.url, valid_data())
        app = FoundingApplication.objects.get()
        self.assertRedirects(response, reverse("founding:thanks", args=[app.public_id]))
        self.assertEqual(app.status, Status.QUOTED)
        self.assertEqual((app.tier, app.quote_price, app.quote_slot_fee), (2, 60_000, 20_000))
        self.assertGreaterEqual(app.quote_expires_at, before + timedelta(days=7))
        self.assertLess(app.quote_expires_at, before + timedelta(days=7, minutes=1))

        page = self.client.get(response["Location"])
        self.assertContains(
            page,
            "Based on 200 students at ₦50,000 a term,\n    your SCHOOLCORD price is ₦60,000 a term.\n"
            "    We'll confirm this on your setup call.",
        )
        self.assertContains(page, "<strong>₦20,000</strong>")
        self.assertContains(page, "This is not an extra charge. It comes off your first term.")
        self.assertContains(page, "Free for Pioneers")
        self.assertContains(page, "₦40,000")  # first-term balance
        self.assertContains(page, "Pay from the account in the name <strong>Bright Future Schools Ltd</strong>")
        self.assertContains(page, app.quote_expires_at.strftime("%-d %B %Y"))
        self.assertContains(page, config.REFUND_LINE.replace("'", "&#x27;"))

    def test_invalid_submit_saves_nothing(self):
        response = self.client.post(self.url, valid_data(whatsapp=""))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(FoundingApplication.objects.exists())

    def test_honeypot(self):
        self.client.post(self.url, valid_data(website="spam.example"))
        self.assertFalse(FoundingApplication.objects.exists())

    @override_settings(RATE_LIMITS_ENABLED=True)
    def test_rate_limited(self):
        from .views import APPLY_CLIENT

        APPLY_CLIENT.clear("127.0.0.1")
        for _ in range(APPLY_CLIENT.limit):
            self.client.post(self.url, valid_data())
        response = self.client.post(self.url, valid_data())
        self.assertEqual(response.status_code, 429)
        self.assertEqual(FoundingApplication.objects.count(), APPLY_CLIENT.limit)
        APPLY_CLIENT.clear("127.0.0.1")

    def test_thanks_needs_the_right_id(self):
        self.assertEqual(self.client.get("/founding/thanks/00000000-0000-0000-0000-000000000000/").status_code, 404)

    @override_settings(BILLING_BANK_NAME="Test Bank", BILLING_ACCOUNT_NUMBER="0011223344", BILLING_ACCOUNT_NAME="SchoolCord Ltd")
    def test_bank_details_from_settings(self):
        response = self.client.post(self.url, valid_data())
        page = self.client.get(response["Location"])
        self.assertContains(page, "0011223344")
        self.assertContains(page, "SchoolCord Ltd")

    @override_settings(BILLING_BANK_NAME="", BILLING_ACCOUNT_NUMBER="", BILLING_ACCOUNT_NAME="")
    def test_without_bank_details_says_whatsapp(self):
        response = self.client.post(self.url, valid_data())
        self.assertContains(self.client.get(response["Location"]), "We'll send you the account details on WhatsApp.")
