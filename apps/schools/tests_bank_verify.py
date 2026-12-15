"""Where parents pay: the Korapay account check, the forms that use it, the
platform owner's Verify button, the school's notification and the backfill."""

from __future__ import annotations

import io
import json
import urllib.error
from io import StringIO
from unittest import mock

from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.core.forms import PaymentAccountForm, SchoolProfileForm
from apps.core.roles import Role
from apps.notifications.models import Kind, Notification
from apps.schools import bank_lookup
from apps.schools.models import Branch, School

KEY = "sk_test_never_logged"


class _Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def reply(body: dict):
    return _Reply(json.dumps(body).encode())


def http_error(code: int):
    return urllib.error.HTTPError("https://api.korapay.com", code, "x", {}, io.BytesIO(b"{}"))


FOUND = {"status": True, "data": {"account_name": "grace  heritage academy", "bank_code": "058"}}


@override_settings(KORAPAY_SECRET_KEY=KEY)
class LookupTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_found_sends_the_documented_request_and_reads_the_name(self):
        with mock.patch("urllib.request.urlopen") as urlopen:
            urlopen.side_effect = [reply({"status": True, "data": []}), reply(FOUND)]
            result = bank_lookup.resolve("GTBank", "0123456789")
        self.assertTrue(result.found)
        self.assertEqual(result.account_name, "GRACE HERITAGE ACADEMY")
        request = urlopen.call_args_list[1].args[0]
        self.assertEqual(request.full_url, "https://api.korapay.com/merchant/api/v1/misc/banks/resolve")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), f"Bearer {KEY}")
        self.assertEqual(json.loads(request.data),
                         {"bank": "058", "account": "0123456789", "currency": "NGN"})

    def test_the_bank_list_from_korapay_is_used_and_cached(self):
        banks = {"status": True, "data": [{"name": "Providus Bank", "code": "101"}]}
        with mock.patch("urllib.request.urlopen", side_effect=[reply(banks)]):
            self.assertEqual(bank_lookup.code_for("providus bank"), "101")
        with mock.patch("urllib.request.urlopen") as urlopen:
            self.assertEqual(bank_lookup.code_for("Providus"), "101")
            urlopen.assert_not_called()

    def test_common_names_match_the_built_in_codes(self):
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")), \
                self.assertLogs("apps.schools.bank_lookup", "WARNING"):
            for typed, code in (("Wema", "035"), ("First Bank", "011"), ("Access", "044"),
                                ("Zenith", "057"), ("OPay", "999992"), ("Moniepoint MFB", "50515")):
                with self.subTest(typed=typed):
                    self.assertEqual(bank_lookup.code_for(typed), code)

    def test_an_account_the_bank_does_not_know_is_not_found(self):
        with mock.patch("urllib.request.urlopen", side_effect=[reply({"data": []}), http_error(400)]):
            result = bank_lookup.resolve("Wema", "0123456789")
        self.assertEqual(result.status, bank_lookup.NOT_FOUND)
        self.assertIn("couldn't find that account at Wema", result.message)

    def test_a_reply_with_no_name_is_not_found(self):
        with mock.patch("urllib.request.urlopen",
                        side_effect=[reply({"data": []}), reply({"status": False, "data": {}})]):
            self.assertEqual(bank_lookup.resolve("Wema", "0123456789").status, bank_lookup.NOT_FOUND)

    def test_timeouts_and_bad_keys_are_unavailable_and_log_no_secret(self):
        for error in (TimeoutError(), urllib.error.URLError("down"), http_error(401), http_error(500)):
            with self.subTest(error=type(error).__name__):
                cache.clear()
                with mock.patch("urllib.request.urlopen", side_effect=[reply({"data": []}), error]), \
                        self.assertLogs("apps.schools.bank_lookup", "WARNING") as logs:
                    result = bank_lookup.resolve("Wema", "0123456789")
                self.assertEqual(result.status, bank_lookup.UNAVAILABLE)
                text = " ".join(logs.output)
                self.assertNotIn(KEY, text)
                self.assertNotIn("0123456789", text)
                self.assertIn("…6789", text)

    def test_an_unknown_bank_is_unavailable_not_refused(self):
        with mock.patch("urllib.request.urlopen", side_effect=[reply({"data": []})]):
            result = bank_lookup.resolve("Bank Of Nowhere", "0123456789")
        self.assertEqual(result.status, bank_lookup.UNAVAILABLE)

    @override_settings(KORAPAY_SECRET_KEY="")
    def test_no_key_means_nothing_is_asked(self):
        with mock.patch("urllib.request.urlopen") as urlopen:
            result = bank_lookup.resolve("Wema", "0123456789")
        urlopen.assert_not_called()
        self.assertEqual(result.status, bank_lookup.UNAVAILABLE)
        self.assertFalse(bank_lookup.is_configured())


def found(name="GRACE HERITAGE ACADEMY"):
    return mock.patch("apps.schools.bank_lookup.resolve",
                      return_value=bank_lookup.Lookup(bank_lookup.FOUND, account_name=name))


def not_found():
    return mock.patch("apps.schools.bank_lookup.resolve", return_value=bank_lookup.Lookup(
        bank_lookup.NOT_FOUND, message="We couldn't find that account at Wema. Check the number."))


def unavailable():
    return mock.patch("apps.schools.bank_lookup.resolve", return_value=bank_lookup.Lookup(
        bank_lookup.UNAVAILABLE, message="We couldn't check the account just now."))


class SchoolTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.school = School.all_objects.create(name="Grace Heritage Academy")
        cls.branch = Branch.all_objects.create(school=cls.school, name="Main")
        cls.owner = User.objects.create_user(
            "gh.owner", password="pw", role=Role.SCHOOL_OWNER, school=cls.school)
        cls.bursar = User.objects.create_user(
            "gh.bursar", password="pw", role=Role.BURSAR, school=cls.school, branch=cls.branch)
        cls.platform = User.objects.create_user("platform", password="pw", role=Role.PLATFORM_OWNER)

    def setUp(self):
        cache.clear()
        self.school.refresh_from_db()


@override_settings(KORAPAY_SECRET_KEY=KEY)
class FormCheckTests(SchoolTestCase):
    def payment_form(self, **data):
        data = {"bank_choice": "Wema", "bank_account_number": "0123456789",
                "bank_account_name": "", **data}
        return PaymentAccountForm(data=data, instance=self.school)

    def test_a_found_account_saves_the_banks_name_and_is_verified(self):
        with found():
            form = self.payment_form(bank_account_name="typed wrong")
            self.assertTrue(form.is_valid(), form.errors)
            form.save()
        self.school.refresh_from_db()
        self.assertEqual(self.school.bank_account_name, "GRACE HERITAGE ACADEMY")
        self.assertEqual(self.school.bank_name, "Wema")
        self.assertIsNotNone(self.school.bank_verified_at)
        self.assertIn("confirmed", form.bank_message)

    def test_the_name_is_not_needed_when_the_bank_supplies_it(self):
        with found():
            self.assertTrue(self.payment_form().is_valid())

    def test_an_account_the_bank_does_not_know_is_a_form_error(self):
        with not_found():
            form = self.payment_form()
            self.assertFalse(form.is_valid())
        self.assertIn("couldn't find that account", form.errors["bank_account_number"][0])

    def test_unavailable_saves_unverified_with_a_message(self):
        with unavailable():
            form = self.payment_form(bank_account_name="Grace Heritage Academy")
            self.assertTrue(form.is_valid(), form.errors)
            form.save()
        self.school.refresh_from_db()
        self.assertIsNone(self.school.bank_verified_at)
        self.assertEqual(self.school.bank_account_name, "GRACE HERITAGE ACADEMY")
        self.assertIn("will confirm this account", form.bank_message)

    def test_unavailable_still_needs_a_typed_name(self):
        with unavailable():
            form = self.payment_form()
            self.assertFalse(form.is_valid())
        self.assertIn("bank_account_name", form.errors)

    def test_changing_the_number_clears_the_verification(self):
        School.all_objects.filter(pk=self.school.pk).update(
            bank_name="Wema", bank_account_number="0123456789",
            bank_account_name="GRACE HERITAGE ACADEMY", bank_verified_at=timezone.now())
        self.school.refresh_from_db()
        data = {"name": self.school.name, "bank_name": "Wema", "bank_account_number": "0987654321",
                "bank_account_name": "GRACE HERITAGE ACADEMY"}
        with unavailable():
            form = SchoolProfileForm(data=data, instance=self.school, can_manage_logo=False)
            self.assertTrue(form.is_valid(), form.errors)
            form.save()
        self.school.refresh_from_db()
        self.assertIsNone(self.school.bank_verified_at)

    def test_saving_other_details_keeps_the_verification(self):
        School.all_objects.filter(pk=self.school.pk).update(
            bank_name="Wema", bank_account_number="0123456789",
            bank_account_name="GRACE HERITAGE ACADEMY", bank_verified_at=timezone.now())
        self.school.refresh_from_db()
        data = {"name": "Grace Heritage Academy, Effurun", "bank_name": "Wema",
                "bank_account_number": "0123456789", "bank_account_name": "grace heritage academy"}
        with mock.patch("apps.schools.bank_lookup.resolve") as resolve:
            form = SchoolProfileForm(data=data, instance=self.school, can_manage_logo=False)
            self.assertTrue(form.is_valid(), form.errors)
            form.save()
            resolve.assert_not_called()
        self.school.refresh_from_db()
        self.assertIsNotNone(self.school.bank_verified_at)

    def test_the_settings_page_shows_the_banks_answer(self):
        self.client.force_login(self.owner)
        with found():
            response = self.client.post(reverse("core:payment_account"), {
                "bank_choice": "Wema", "bank_account_number": "0123456789"}, follow=True)
        self.assertContains(response, "The bank confirmed this account: GRACE HERITAGE ACADEMY.")


class VerifyButtonTests(SchoolTestCase):
    def setUp(self):
        super().setUp()
        School.all_objects.filter(pk=self.school.pk).update(
            bank_name="Wema", bank_account_number="0123456789",
            bank_account_name="GRACE HERITAGE ACADEMY", bank_verified_at=None)
        self.url = reverse("core:school_bank_verify", args=[self.school.pk])

    def test_the_platform_owner_verifies_and_the_school_is_told(self):
        self.client.force_login(self.platform)
        response = self.client.post(self.url, {"verified": "on"})
        self.assertRedirects(response, reverse("core:platform_school", args=[self.school.pk]),
                             fetch_redirect_response=False)
        self.school.refresh_from_db()
        self.assertIsNotNone(self.school.bank_verified_at)
        told = Notification.objects.filter(kind=Kind.BANK_ACCOUNT)
        self.assertEqual({n.recipient for n in told}, {self.owner, self.bursar})
        self.assertEqual({n.title for n in told}, {"Your bank account is verified"})
        self.assertIn("Parents can now find Grace Heritage Academy and pay fees", told.first().body)

    def test_removing_it_tells_the_school_too(self):
        School.all_objects.filter(pk=self.school.pk).update(bank_verified_at=timezone.now())
        self.client.force_login(self.platform)
        self.client.post(self.url, {"verified": "off"})
        self.school.refresh_from_db()
        self.assertIsNone(self.school.bank_verified_at)
        self.assertTrue(Notification.objects.filter(
            kind=Kind.BANK_ACCOUNT, title="Your bank account needs checking again").exists())

    def test_no_account_cannot_be_verified(self):
        School.all_objects.filter(pk=self.school.pk).update(bank_account_number="")
        self.client.force_login(self.platform)
        self.client.post(self.url, {"verified": "on"})
        self.school.refresh_from_db()
        self.assertIsNone(self.school.bank_verified_at)

    @override_settings(KORAPAY_SECRET_KEY=KEY)
    def test_with_korapay_the_bank_is_asked_first(self):
        self.client.force_login(self.platform)
        with not_found():
            self.client.post(self.url, {"verified": "on"})
        self.school.refresh_from_db()
        self.assertIsNone(self.school.bank_verified_at)
        with found("GRACE HERITAGE ACADEMY LTD"):
            self.client.post(self.url, {"verified": "on"})
        self.school.refresh_from_db()
        self.assertIsNotNone(self.school.bank_verified_at)
        self.assertEqual(self.school.bank_account_name, "GRACE HERITAGE ACADEMY LTD")

    def test_school_staff_cannot_verify_themselves(self):
        for person in (self.owner, self.bursar):
            with self.subTest(role=person.role):
                self.client.force_login(person)
                self.assertEqual(self.client.post(self.url, {"verified": "on"}).status_code, 403)
        self.school.refresh_from_db()
        self.assertIsNone(self.school.bank_verified_at)

    def test_the_platform_page_shows_the_state_and_the_button(self):
        self.client.force_login(self.platform)
        response = self.client.get(reverse("core:platform_school", args=[self.school.pk]))
        self.assertContains(response, "Not verified.")
        self.assertContains(response, "Verify bank account")


class ResolveEndpointTests(SchoolTestCase):
    url = reverse("core:bank_resolve")

    def test_school_staff_who_cannot_edit_the_account_are_refused(self):
        self.client.force_login(self.bursar)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_without_a_key_it_says_to_type_the_name(self):
        self.client.force_login(self.owner)
        data = self.client.get(self.url, {"bank": "Wema", "account": "0123456789"}).json()
        self.assertEqual(data["status"], "unavailable")

    @override_settings(KORAPAY_SECRET_KEY=KEY)
    def test_the_owner_gets_the_banks_name(self):
        self.client.force_login(self.owner)
        with found():
            data = self.client.get(self.url, {"bank": "Wema", "account": "0123456789"}).json()
        self.assertEqual(data, {"status": "found", "account_name": "GRACE HERITAGE ACADEMY", "message": ""})

    @override_settings(KORAPAY_SECRET_KEY=KEY, RATE_LIMITS_ENABLED=True)
    def test_it_is_rate_limited(self):
        from apps.core.ratelimit import BANK_RESOLVE

        self.client.force_login(self.owner)
        with found():
            for _ in range(BANK_RESOLVE.limit):
                self.client.get(self.url, {"bank": "Wema", "account": "0123456789"})
            self.assertEqual(
                self.client.get(self.url, {"bank": "Wema", "account": "0123456789"}).status_code, 429)


class BackfillCommandTests(SchoolTestCase):
    def setUp(self):
        super().setUp()
        School.all_objects.filter(pk=self.school.pk).update(
            bank_name="Wema", bank_account_number="0123456789",
            bank_account_name="typed", bank_verified_at=None)

    def run_command(self, *args):
        out = StringIO()
        call_command("verify_bank_accounts", *args, stdout=out)
        return out.getvalue()

    def test_needs_the_key(self):
        with self.assertRaises(CommandError):
            self.run_command()

    @override_settings(KORAPAY_SECRET_KEY=KEY)
    def test_a_dry_run_saves_nothing(self):
        with found():
            output = self.run_command()
        self.assertIn("1 confirmed", output)
        self.school.refresh_from_db()
        self.assertIsNone(self.school.bank_verified_at)

    @override_settings(KORAPAY_SECRET_KEY=KEY)
    def test_commit_verifies_what_the_bank_confirms(self):
        with found():
            self.run_command("--commit")
        self.school.refresh_from_db()
        self.assertIsNotNone(self.school.bank_verified_at)
        self.assertEqual(self.school.bank_account_name, "GRACE HERITAGE ACADEMY")
