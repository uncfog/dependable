"""The email and phone a person gives for their own account must be real ones."""

from __future__ import annotations

from unittest import mock

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from . import contact_checks as checks


def refused(function, value) -> str:
    try:
        function(value)
    except ValidationError as error:
        return error.code or "invalid"
    return ""


class EmailTests(SimpleTestCase):
    def test_good_addresses_pass_and_are_tidied(self):
        self.assertEqual(checks.check_email("  ada.obi@Gmail.com "), "ada.obi@gmail.com")
        self.assertEqual(checks.check_email("bursar@riverbank.sch.ng"), "bursar@riverbank.sch.ng")

    def test_badly_written(self):
        for value in ("ada", "ada@", "@gmail.com", "ada@gmail", "ada gmail.com", "ada@@gmail.com"):
            with self.subTest(value=value):
                self.assertTrue(refused(checks.check_email, value))

    def test_misspelt_provider_suggests_the_right_one(self):
        with self.assertRaisesMessage(ValidationError, "Did you mean ada@gmail.com?"):
            checks.check_email("ada@gmial.com")

    def test_disposable_addresses_and_their_subdomains(self):
        self.assertEqual(refused(checks.check_email, "x@mailinator.com"), "email_disposable")
        self.assertEqual(refused(checks.check_email, "x@inbox.mailinator.com"), "email_disposable")
        self.assertFalse(checks.is_disposable("gmail.com"))
        self.assertFalse(checks.is_disposable("yahoo.com"))
        self.assertGreater(len(checks.disposable_domains()), 1000)


def fake_resolver(answers):
    """A dnspython resolver whose answers come from ``answers[(domain, kind)]``."""
    import dns.resolver

    class Resolver:
        lifetime = 0

        def resolve(self, domain, kind):
            result = answers.get((domain, kind), dns.resolver.NoAnswer)
            if isinstance(result, type) and issubclass(result, Exception):
                raise result()
            if isinstance(result, Exception):
                raise result
            return result

    return Resolver


class DomainLookupTests(SimpleTestCase):
    def setUp(self):
        checks.takes_email.cache_clear()
        self.addCleanup(checks.takes_email.cache_clear)

    def lookup(self, domain, answers):
        with mock.patch("dns.resolver.Resolver", fake_resolver(answers)):
            return checks.takes_email(domain)

    def test_answers(self):
        import dns.exception
        import dns.resolver

        mx = [mock.Mock(exchange="mx.school.ng.")]
        self.assertTrue(self.lookup("school.ng", {("school.ng", "MX"): mx}))
        self.assertFalse(self.lookup("nope.ng", {("nope.ng", "MX"): dns.resolver.NXDOMAIN}))
        self.assertFalse(self.lookup("nomail.ng", {("nomail.ng", "MX"): [mock.Mock(exchange=".")]}))
        self.assertTrue(self.lookup("a.ng", {("a.ng", "A"): ["1.2.3.4"]}))
        self.assertFalse(self.lookup("empty.ng", {}))
        # A slow or broken DNS server never stops a sign-up.
        self.assertTrue(self.lookup("slow.ng", {("slow.ng", "MX"): dns.exception.Timeout}))

    @override_settings(EMAIL_DNS_CHECK=True)
    def test_a_domain_that_does_not_exist_is_refused(self):
        with mock.patch.object(checks, "takes_email", return_value=False):
            self.assertEqual(refused(checks.check_email, "ada@schoolll.ng"), "email_domain")
        with mock.patch.object(checks, "takes_email", return_value=True):
            self.assertEqual(checks.check_email("ada@school.ng"), "ada@school.ng")

    @override_settings(EMAIL_DNS_CHECK=False)
    def test_no_lookup_when_switched_off(self):
        with mock.patch.object(checks, "takes_email") as lookup:
            checks.check_email("ada@school.test")
        lookup.assert_not_called()


class PhoneTests(SimpleTestCase):
    def test_real_numbers_in_any_usual_form(self):
        for value in ("0803 123 4567", "+234 803 123 4567", "2348031234567", "07061234567", "09151234567"):
            with self.subTest(value=value):
                self.assertTrue(checks.check_phone(value).startswith("0"))

    def test_not_a_mobile(self):
        for value in ("0803", "0603 123 4567", "01 234 5678", "080312345678", "abc"):
            with self.subTest(value=value):
                self.assertTrue(refused(checks.check_phone, value))

    def test_filler_numbers(self):
        for value in ("08000000000", "08111111111", "08012345678", "09087654321"):
            with self.subTest(value=value):
                self.assertEqual(refused(checks.check_phone, value), "phone_filler")


class FormsUseTheChecksTests(TestCase):
    def test_signup_refuses_a_disposable_email_and_a_filler_phone(self):
        from .forms import SchoolSignupForm

        form = SchoolSignupForm(data={"email": "head@mailinator.com", "phone": "08000000000"})
        form.is_valid()
        self.assertIn("disposable", str(form.errors.get("email")))
        self.assertIn("real number", str(form.errors.get("phone")))

    def test_staff_invite_refuses_a_disposable_email(self):
        from django.contrib.auth import get_user_model

        from apps.core.roles import Role
        from apps.schools.models import Branch, School

        school = School.all_objects.create(name="Eris")
        branch = Branch.all_objects.create(school=school, name="Main")
        owner = get_user_model().objects.create_user("o", password="pw", role=Role.SCHOOL_OWNER, school=school)
        self.client.force_login(owner)
        response = self.client.post(reverse("staff:create"), {
            "full_name": "New Bursar", "email": "b@yopmail.com", "role": Role.BURSAR,
            "branch": branch.pk, "job_title": "", "phone": "",
        })
        self.assertContains(response, "disposable")
        self.assertFalse(get_user_model().objects.filter(email="b@yopmail.com").exists())
