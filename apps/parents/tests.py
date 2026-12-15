"""The parent app, end to end: sign in, find, confirm, pay, and the bursar's check."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.academics.models import Class, Level
from apps.core.roles import Role
from apps.fees.models import FeeComponent, FeeStructure, Term, TermSequence
from apps.notifications.models import Notification
from apps.payments import allocation
from apps.payments.models import Payment, PaymentSource, PaymentStatus
from apps.schools.models import Branch, School, SchoolModule
from apps.students.models import Sex, Student

from apps.core.ratelimit import DIRECTORY_ASK_CLIENT
from apps.directory.models import DirectoryInterest, DirectorySchool

from . import services
from .models import ParentAccount, ParentAppSettings, ParentLink, ParentPayment, SplitRule

D = Decimal
CODE = 123456


def child(pk, owed):
    return allocation.SplitChild(student=SimpleNamespace(pk=pk, full_name=f"C{pk}"), owed=D(owed))


class ProportionalSplitTests(SimpleTestCase):
    def test_shares_follow_what_each_owes(self):
        shares = allocation.plan_split("40000", [child(1, "50000"), child(2, "30000")], "proportional")
        self.assertEqual(shares, {1: D("25000"), 2: D("15000")})

    def test_rounding_never_loses_or_adds_a_kobo(self):
        kids = [child(1, "185000"), child(2, "210000"), child(3, "95000")]
        shares = allocation.plan_split("100000", kids, "proportional")
        self.assertEqual(sum(shares.values()), D("100000"))
        self.assertEqual(shares[1], D("37755.10"))

    def test_never_more_than_owed(self):
        shares = allocation.plan_split("90000", [child(1, "10000"), child(2, "20000")], "proportional")
        self.assertEqual(shares, {1: D("10000"), 2: D("20000")})


class ParentAppTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.school = School.all_objects.create(
            name="Grace Heritage Academy", town="Effurun, Delta State",
            bank_name="Zenith Bank", bank_account_number="1234567890",
            bank_account_name="Grace Heritage Academy",
            bank_verified_at=timezone.now(),
        )
        SchoolModule.all_objects.create(school=cls.school, key="parents", enabled=True)
        cls.closed = School.all_objects.create(name="Grace Closed School")
        cls.branch = Branch.all_objects.create(school=cls.school, name="Main")
        cls.p4 = Class.all_objects.create(
            branch=cls.branch, name="Primary 4", level=Level.PRIMARY, year_in_level=4
        )
        cls.term = Term.all_objects.create(
            branch=cls.branch, name="First Term 2026/2027", academic_year="2026/2027",
            sequence=TermSequence.FIRST, is_current=True,
        )
        structure = FeeStructure.all_objects.create(school_class=cls.p4, term=cls.term)
        FeeComponent.all_objects.create(fee_structure=structure, name="Tuition", amount=D("40000"))
        FeeComponent.all_objects.create(
            fee_structure=structure, name="Books", amount=D("10000"), position=1
        )
        cls.ejiro = cls.student("GH/1", "Ejiro", "Okafor", "Ngozi Okafor", "08031112345")
        cls.chioma = cls.student("GH/2", "Chioma", "Okafor", "Ngozi Okafor", "0803 111 2345")
        cls.other = cls.student("GH/3", "Ejiro", "Bello", "Musa Bello", "08099998888")
        cls.bursar = User.objects.create_user(
            "gh.bursar", password="pw", role=Role.BURSAR, school=cls.school, branch=cls.branch
        )
        cls.owner = User.objects.create_user(
            "gh.owner", password="pw", role=Role.SCHOOL_OWNER, school=cls.school
        )

    @classmethod
    def student(cls, number, first, last, parent, phone):
        return Student.all_objects.create(
            branch=cls.branch, school_class=cls.p4, admission_number=number,
            first_name=first, last_name=last, sex=Sex.FEMALE,
            parent_name=parent, parent_phone=phone,
        )

    def sign_in(self, phone="08031112345"):
        with mock.patch("apps.parents.signin.secrets.randbelow", return_value=CODE):
            self.client.post(reverse("parents:signin"), {"phone": phone})
        response = self.client.post(reverse("parents:signin"), {"code": str(CODE)})
        self.assertEqual(response.status_code, 302)
        return ParentAccount.objects.get(phone=phone.replace(" ", ""))

    def link_ejiro(self, phone="08031112345"):
        parent = self.sign_in(phone)
        self.client.post(
            reverse("parents:find_child", args=[self.school.slug]),
            {"parent_name": "Mrs Ngozi Okafor", "child_name": "Ejiro Okafor"},
        )
        self.client.post(
            reverse("parents:confirm", args=[self.school.slug]), {"digit": ["3", "4", "5"]}
        )
        if phone != "08031112345":
            # Tests signed in on another number want Ejiro on her own.
            ParentLink.objects.filter(parent=parent, student=self.chioma).delete()
        return parent


class BankVerificationTests(ParentAppTestCase):
    """A school is listed and payable only once its bank account is verified."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.unverified = School.all_objects.create(
            name="Grace Unverified College", town="Warri, Delta State",
            bank_name="Zenith Bank", bank_account_number="0987654321",
            bank_account_name="Grace Unverified College",
        )
        SchoolModule.all_objects.create(school=cls.unverified, key="parents", enabled=True)

    def test_an_unverified_school_is_listed_but_not_payable(self):
        self.sign_in()
        response = self.client.get(reverse("parents:find_school"), {"q": "grace"})
        self.assertContains(response, "Grace Heritage Academy")
        self.assertNotIn(self.unverified, response.context["schools"])
        self.assertIn(self.unverified, response.context["waiting_schools"])
        self.assertNotIn(self.school, response.context["waiting_schools"])
        html = response.content.decode()
        waiting = html.split("data-waiting-list", 1)[1].split("Can't find your school?", 1)[0]
        waiting = waiting.split("Other schools", 1)[0]
        self.assertIn("Grace Unverified College", waiting)
        self.assertIn("Not taking payments yet", waiting)
        self.assertNotIn("<a ", waiting)
        self.assertNotIn("<form", waiting)
        self.assertNotIn(reverse("parents:find_child", args=[self.unverified.slug]), html)
        self.assertNotIn(self.unverified, services.schools_for_parents("grace"))

    def test_an_unverified_school_cannot_be_paid(self):
        self.assertFalse(services.school_takes_parents(self.unverified))
        self.assertIsNone(services.school_by_slug(self.unverified.slug))
        self.sign_in()
        response = self.client.get(reverse("parents:find_child", args=[self.unverified.slug]))
        self.assertEqual(response.status_code, 404)

    def test_on_by_default_but_still_unlisted_until_verified(self):
        fresh = School.all_objects.create(name="Grace Fresh Academy")
        self.assertFalse(SchoolModule.all_objects.filter(school=fresh).exists())
        self.assertNotIn(fresh, services.schools_for_parents("grace"))
        fresh.bank_verified_at = timezone.now()
        fresh.save(update_fields=["bank_verified_at"])
        self.assertIn(fresh, services.schools_for_parents("grace"))
        self.assertTrue(services.school_takes_parents(fresh))

    def test_a_school_that_switches_it_off_is_not_listed(self):
        SchoolModule.all_objects.filter(school=self.school, key="parents").update(enabled=False)
        self.assertNotIn(self.school, services.schools_for_parents("grace"))

    def test_verifying_lists_it(self):
        self.unverified.bank_verified_at = timezone.now()
        self.unverified.save(update_fields=["bank_verified_at"])
        self.assertIn(self.unverified, services.schools_for_parents("unverified"))


class DirectoryTests(ParentAppTestCase):
    """Schools not on SchoolCord show under Other schools, and can never be paid."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.entry = DirectorySchool.objects.create(
            name="Grace Directory College", slug="grace-directory-college",
            town="Sapele", state="Delta",
        )

    def tearDown(self):
        cache.clear()

    def test_a_directory_school_cannot_be_paid(self):
        self.assertIsNone(services.school_by_slug(self.entry.slug))
        self.link_ejiro()
        for name in ("find_child", "confirm", "fees"):
            response = self.client.get(reverse(f"parents:{name}", args=[self.entry.slug]))
            self.assertIn(response.status_code, (302, 404), name)
            self.assertNotEqual(response.status_code, 200, name)
        response = self.client.get(reverse("parents:find_child", args=[self.entry.slug]))
        self.assertEqual(response.status_code, 404)

    def test_a_directory_school_is_listed_apart_with_no_pay_button(self):
        self.sign_in()
        response = self.client.get(reverse("parents:find_school"), {"q": "grace"})
        self.assertEqual(response.context["directory_schools"], [self.entry])
        self.assertNotIn(self.entry, response.context["schools"])
        html = response.content.decode()
        self.assertIn("Schools on SchoolCord take payments here.", html)
        self.assertNotIn("Only schools verified by", html)
        self.assertIn("Other schools", html)
        # The Other schools list, up to the "Can't find your school?" card.
        section = html.split("data-directory-list", 1)[1].split("Can't find your school?", 1)[0]
        self.assertIn("Not on SchoolCord yet", section)
        self.assertIn("Ask this school to join", section)
        self.assertIn(reverse("parents:ask_to_join", args=[self.entry.slug]), section)
        self.assertNotIn(reverse("parents:find_child", args=[self.entry.slug]), html)
        self.assertNotIn("/parents/pay/", section)
        self.assertNotIn(">Pay", section)

    def test_the_directory_shows_before_any_search(self):
        self.sign_in()
        response = self.client.get(reverse("parents:find_school"))
        self.assertEqual(response.context["directory_schools"], [self.entry])
        self.assertContains(response, "Other schools")
        self.assertContains(response, "Ask this school to join")

    def test_a_linked_directory_school_is_not_shown_twice(self):
        self.entry.school = self.school
        self.entry.save()
        self.sign_in()
        response = self.client.get(reverse("parents:find_school"), {"q": "grace"})
        self.assertEqual(response.context["directory_schools"], [])

    def test_a_join_request_stores_no_parent_details(self):
        parent = self.sign_in()
        response = self.client.post(
            reverse("parents:ask_to_join", args=[self.entry.slug]), {"q": "grace"}
        )
        self.assertRedirects(
            response, reverse("parents:find_school") + "?q=grace", fetch_redirect_response=False
        )
        interest = DirectoryInterest.objects.get()
        self.assertEqual(interest.school, self.entry)
        self.assertEqual(
            {f.name for f in DirectoryInterest._meta.concrete_fields}, {"id", "school", "created_at"}
        )
        row = DirectoryInterest.objects.values().get()
        self.assertEqual(set(row), {"id", "school_id", "created_at"})
        self.assertNotIn(parent.phone, " ".join(str(v) for v in row.values()))

    def test_join_requests_need_a_parent_and_a_post(self):
        url = reverse("parents:ask_to_join", args=[self.entry.slug])
        self.assertEqual(self.client.post(url).status_code, 302)
        self.assertFalse(DirectoryInterest.objects.exists())
        self.sign_in()
        self.assertEqual(self.client.get(url).status_code, 405)
        self.entry.school = self.school
        self.entry.save()
        self.assertEqual(self.client.post(url).status_code, 404)

    @override_settings(RATE_LIMITS_ENABLED=True)
    def test_join_requests_are_rate_limited(self):
        self.sign_in()
        url = reverse("parents:ask_to_join", args=[self.entry.slug])
        self.client.post(url)
        self.client.post(url)
        # One parent counts once a day for each school.
        self.assertEqual(DirectoryInterest.objects.count(), 1)
        for _ in range(DIRECTORY_ASK_CLIENT.limit):
            self.client.post(url)
        self.assertTrue(DIRECTORY_ASK_CLIENT.is_exhausted("127.0.0.1"))


class SignInTests(ParentAppTestCase):
    def test_a_parent_signs_in_with_the_code_texted_to_them(self):
        parent = self.sign_in()
        self.assertEqual(self.client.session["parent_account_id"], parent.pk)

    def test_a_wrong_code_is_refused(self):
        with mock.patch("apps.parents.signin.secrets.randbelow", return_value=CODE):
            self.client.post(reverse("parents:signin"), {"phone": "08031112345"})
        response = self.client.post(reverse("parents:signin"), {"code": "000000"})
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("parent_account_id", self.client.session)

    def test_parent_pages_need_a_parent(self):
        response = self.client.get(reverse("parents:home"))
        self.assertRedirects(
            response, f"{reverse('parents:signin')}?next={reverse('parents:home')}",
            fetch_redirect_response=False,
        )

    def test_a_parent_is_never_a_member_of_staff(self):
        self.sign_in()
        response = self.client.get(reverse("payments:index"))
        self.assertEqual(response.status_code, 302)


class FindAndConfirmTests(ParentAppTestCase):
    def test_only_schools_with_the_parent_app_are_listed(self):
        # The parent app is on by default; this school has switched it off.
        SchoolModule.all_objects.create(school=self.closed, key="parents", enabled=False)
        self.sign_in()
        response = self.client.get(reverse("parents:find_school"), {"q": "grace"})
        self.assertContains(response, "Grace Heritage Academy")
        self.assertNotContains(response, "Grace Closed School")
        self.assertEqual(
            self.client.get(reverse("parents:find_child", args=[self.closed.slug])).status_code, 404
        )

    def test_the_parent_name_must_match_the_record(self):
        self.sign_in()
        response = self.client.post(
            reverse("parents:find_child", args=[self.school.slug]),
            {"parent_name": "Somebody Else", "child_name": "Ejiro Okafor"},
        )
        self.assertEqual(response.status_code, 404)
        self.assertNotContains(response, "Primary 4", status_code=404)

    def test_wrong_digits_link_nothing(self):
        self.sign_in("08070000000")
        self.client.post(
            reverse("parents:find_child", args=[self.school.slug]),
            {"parent_name": "Ngozi Okafor", "child_name": "Okafor Ejiro"},
        )
        response = self.client.post(
            reverse("parents:confirm", args=[self.school.slug]), {"digit": ["9", "9", "9"]}
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(ParentLink.objects.exists())

    def test_confirming_links_the_child_and_their_siblings_on_the_same_number(self):
        parent = self.link_ejiro()
        linked = set(parent.active_links().values_list("student_id", flat=True))
        self.assertEqual(linked, {self.ejiro.pk, self.chioma.pk})
        response = self.client.get(reverse("parents:home"))
        self.assertContains(response, "Total outstanding for 2 children")
        self.assertContains(response, "₦100,000")
        self.assertNotContains(response, "Bello")

    def test_siblings_follow_the_number_on_file_not_the_one_typed(self):
        parent = self.sign_in("08070000000")
        self.client.post(
            reverse("parents:find_child", args=[self.school.slug]),
            {"parent_name": "Ngozi Okafor", "child_name": "Ejiro Okafor"},
        )
        self.client.post(reverse("parents:confirm", args=[self.school.slug]), {"digits": "345"})
        linked = set(parent.active_links().values_list("student_id", flat=True))
        self.assertEqual(linked, {self.ejiro.pk, self.chioma.pk})


class ShownCodeTests(ParentAppTestCase):
    def test_the_code_is_shown_on_screen_and_nothing_is_sent(self):
        with mock.patch("apps.messaging.providers.get_provider") as provider:
            with mock.patch("apps.parents.signin.secrets.randbelow", return_value=CODE):
                response = self.client.post(
                    reverse("parents:signin"), {"phone": "08031112345"}, follow=True
                )
        provider.assert_not_called()
        self.assertContains(response, "Your SchoolCord code")
        self.assertContains(response, str(CODE))
        self.assertNotContains(response, "SMS")

    def test_a_number_alone_never_opens_an_accounts_children(self):
        self.link_ejiro()
        # Someone else, on another phone, types the same number and the shown code.
        stranger = self.client_class()
        with mock.patch("apps.parents.signin.secrets.randbelow", return_value=CODE):
            stranger.post(reverse("parents:signin"), {"phone": "08031112345"})
        stranger.post(reverse("parents:signin"), {"code": str(CODE)})
        self.assertRedirects(stranger.get(reverse("parents:home")),
                             reverse("parents:find_school"), fetch_redirect_response=False)
        self.assertContains(stranger.get(reverse("parents:find_school")),
                            "find one of them and confirm")
        self.assertEqual(
            stranger.get(reverse("parents:fees", args=[self.school.slug])).status_code, 404
        )
        # The parent's own phone still sees them.
        self.assertContains(self.client.get(reverse("parents:home")), "Ejiro")

    def test_a_new_phone_sees_the_children_after_confirming_one(self):
        self.link_ejiro()
        self.client.post(reverse("parents:signout"))
        self.client.cookies.pop("sc_parent_device", None)
        self.link_ejiro()
        response = self.client.get(reverse("parents:home"))
        self.assertContains(response, "Ejiro")
        self.assertContains(response, "Chioma")

    def test_signing_out_keeps_this_phone_trusted(self):
        self.link_ejiro()
        self.client.post(reverse("parents:signout"))
        self.sign_in()
        self.assertContains(self.client.get(reverse("parents:home")), "Ejiro")

    def test_a_tampered_device_cookie_is_ignored(self):
        self.link_ejiro()
        self.client.cookies["sc_parent_device"] = "1:forged"
        self.assertEqual(self.client.get(reverse("parents:home")).status_code, 302)

    def test_the_receipt_can_be_shared_on_whatsapp(self):
        self.link_ejiro("08070000000")
        self.client.post(reverse("parents:fees", args=[self.school.slug]), {"mode": "full"})
        response = self.client.post(reverse("parents:transfer"), {}, follow=True)
        self.assertContains(response, "Share on WhatsApp")
        self.assertContains(response, "https://wa.me/?text=SchoolCord%20receipt%20PP-")
        self.assertContains(response, "Ejiro")


class PayingTests(ParentAppTestCase):
    def test_paying_in_full_waits_for_the_bursar_then_counts(self):
        self.link_ejiro("08070000000")
        response = self.client.get(reverse("parents:fees", args=[self.school.slug]))
        self.assertContains(response, "Tuition")
        self.client.post(reverse("parents:fees", args=[self.school.slug]), {"mode": "full"})
        response = self.client.get(reverse("parents:transfer"))
        self.assertContains(response, "1234567890")
        code = services.pay_code_for(self.ejiro)
        self.assertContains(response, code)
        response = self.client.post(reverse("parents:transfer"), {"date_paid": ""})
        report = ParentPayment.objects.get()
        self.assertRedirects(response, reverse("parents:receipt", args=[report.reference]))

        payment = report.child_payments().get()
        self.assertEqual(payment.amount, D("50000"))
        self.assertEqual(payment.status, PaymentStatus.PENDING)
        self.assertEqual(payment.source, PaymentSource.PARENT)
        self.assertEqual(payment.reference, code)
        self.assertContains(self.client.get(response.url), "will confirm it")

        # The bursar sees it in Pending receipts, and is told who sent it.
        bursar = self.client_class()
        bursar.force_login(self.bursar)
        self.assertContains(bursar.get(reverse("payments:pending")), "From the parent app")
        bodies = [n.body for n in Notification.objects.filter(recipient=self.bursar)]
        self.assertTrue(any("says they transferred it" in body for body in bodies), bodies)

        payment.confirm(by=self.bursar)
        self.assertContains(self.client.get(response.url), "fees are paid")

    def test_part_payment_for_several_children_follows_the_school_rule(self):
        Payment.all_objects.create(
            student=self.chioma, term=self.term, amount=D("20000"),
            status=PaymentStatus.CONFIRMED,
        )
        self.link_ejiro()
        self.client.post(
            reverse("parents:fees", args=[self.school.slug]),
            {"mode": "part", "amount": "40,000"},
        )
        self.client.post(reverse("parents:method"), {"method": "transfer"})
        self.client.post(reverse("parents:transfer"), {})
        shares = {
            p.student_id: p.amount
            for p in ParentPayment.objects.get().child_payments()
        }
        self.assertEqual(shares, {self.ejiro.pk: D("25000"), self.chioma.pk: D("15000")})

    def test_shares_are_whole_naira_and_add_up(self):
        Payment.all_objects.create(
            student=self.chioma, term=self.term, amount=D("20000"),
            status=PaymentStatus.CONFIRMED,
        )
        children = services.balances([self.ejiro, self.chioma])
        shares = services.plan_shares(self.school, children, D("10001"), part=True)
        self.assertEqual(shares, {self.ejiro.pk: D("6251"), self.chioma.pk: D("3750")})

    def test_equal_rule(self):
        ParentAppSettings.objects.create(school=self.school, split_rule=SplitRule.EQUAL)
        self.link_ejiro()
        self.client.post(
            reverse("parents:fees", args=[self.school.slug]), {"mode": "part", "amount": "30000"},
        )
        self.client.post(reverse("parents:transfer"), {})
        amounts = sorted(p.amount for p in ParentPayment.objects.get().child_payments())
        self.assertEqual(amounts, [D("15000"), D("15000")])

    def test_several_children_cannot_be_paid_more_than_they_owe_together(self):
        self.link_ejiro()
        response = self.client.post(
            reverse("parents:fees", args=[self.school.slug]), {"mode": "part", "amount": "500000"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("parent_draft", self.client.session)

    def test_a_slip_is_kept_with_the_payment(self):
        self.link_ejiro("08070000000")
        self.client.post(reverse("parents:fees", args=[self.school.slug]), {"mode": "full"})
        slip = SimpleUploadedFile("slip.pdf", b"%PDF-1.4 test", content_type="application/pdf")
        self.client.post(reverse("parents:transfer"), {"slip": slip})
        self.assertTrue(ParentPayment.objects.get().child_payments().get().has_attachment)

    def test_a_receipt_is_only_for_whoever_paid(self):
        self.link_ejiro("08070000000")
        self.client.post(reverse("parents:fees", args=[self.school.slug]), {"mode": "full"})
        self.client.post(reverse("parents:transfer"), {})
        url = reverse("parents:receipt", args=[ParentPayment.objects.get().reference])
        self.assertEqual(self.client_class().get(url).status_code, 404)

    def test_a_school_never_linked_is_not_payable(self):
        self.sign_in()
        response = self.client.get(reverse("parents:fees", args=[self.school.slug]))
        self.assertEqual(response.status_code, 404)


class PayCodeTests(ParentAppTestCase):
    def test_anyone_can_pay_with_a_code_and_sees_only_the_first_name(self):
        code = services.pay_code_for(self.ejiro)
        response = self.client.post(reverse("parents:paycode"), {"code": code.lower()}, follow=True)
        self.assertContains(response, "Ejiro")
        self.assertNotContains(response, "Okafor")
        self.client.post(reverse("parents:paycode"), {"continue": "1", "amount": "20000"})
        response = self.client.post(reverse("parents:transfer"), {})
        self.assertEqual(response.status_code, 400)  # the payer's name is needed
        response = self.client.post(reverse("parents:transfer"), {"payer_name": "Uncle Tunde"})
        report = ParentPayment.objects.get()
        self.assertTrue(report.via_code)
        self.assertTrue(report.is_part)
        self.assertEqual(report.child_payments().get().amount, D("20000"))
        self.assertEqual(self.client.get(response.url).status_code, 200)

    def test_an_unknown_code_reveals_nothing(self):
        response = self.client.post(reverse("parents:paycode"), {"code": "CD-ZZZZZ"})
        self.assertEqual(response.status_code, 404)

    def test_a_code_at_an_unverified_school_says_why_then_works_once_verified(self):
        School.all_objects.filter(pk=self.school.pk).update(bank_verified_at=None)
        code = services.pay_code_for(self.ejiro)
        response = self.client.post(reverse("parents:paycode"), {"code": code})
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "This code is for Grace Heritage Academy", status_code=409)
        self.assertContains(response, "need to confirm their bank account", status_code=409)
        self.assertNotContains(response, "We don't recognise", status_code=409)
        self.assertNotIn("parent_code_student", self.client.session)
        # The platform owner verifies the account: the same code now works.
        School.all_objects.filter(pk=self.school.pk).update(bank_verified_at=timezone.now())
        response = self.client.post(reverse("parents:paycode"), {"code": code}, follow=True)
        self.assertContains(response, "Ejiro")

    def test_a_code_typed_any_way_is_recognised(self):
        code = services.pay_code_for(self.ejiro)
        bare = code.split("-", 1)[1]
        for typed in (code, code.lower(), bare, bare.lower(), f" {code[:2]} {bare} "):
            with self.subTest(typed=typed):
                self.assertEqual(services.code_owner(typed), self.ejiro)


class StaffSideTests(ParentAppTestCase):
    def test_the_bursar_reads_the_page_and_the_pay_codes(self):
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("parent_app:index"))
        self.assertContains(response, "Payment rules")
        self.assertNotContains(response, "Save rules")
        response = self.client.get(reverse("parent_app:pay_codes"))
        self.assertContains(response, services.pay_code_for(self.ejiro))
        self.assertEqual(
            self.client.post(reverse("parent_app:index"), {"split_rule": "equal"}).status_code, 403
        )

    def test_the_owner_sets_the_rule(self):
        self.client.force_login(self.owner)
        self.client.post(reverse("parent_app:index"), {"split_rule": "oldest"})
        self.assertEqual(services.split_rule_for(self.school), SplitRule.OLDEST)

    def test_switched_off_the_page_is_closed(self):
        SchoolModule.all_objects.filter(school=self.school).update(enabled=False)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("parent_app:index")).status_code, 403)

    def test_the_student_profile_shows_the_pay_code(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.ejiro.get_absolute_url())
        self.assertContains(response, services.pay_code_for(self.ejiro))


class EdgeTests(ParentAppTestCase):
    """The refusals and guards: each one keeps a parent, or a stranger, where they belong."""

    def test_phone_numbers_are_read_in_local_form(self):
        from . import signin

        self.assertEqual(signin.valid_phone("+234 803 111 2345"), "08031112345")
        self.assertEqual(signin.valid_phone("8031112345"), "08031112345")
        self.assertEqual(signin.valid_phone("12345"), "")

    def test_a_bad_number_is_refused(self):
        response = self.client.post(reverse("parents:signin"), {"phone": "12"})
        self.assertEqual(response.status_code, 400)

    def test_change_number_starts_again(self):
        self.client.post(reverse("parents:signin"), {"phone": "08031112345"})
        response = self.client.get(reverse("parents:signin") + "?change=1")
        self.assertNotIn("parent_pending_phone", self.client.session)
        self.assertEqual(response.status_code, 200)

    def test_a_code_with_no_number_goes_back(self):
        response = self.client.post(reverse("parents:signin"), {"code": "123456"})
        self.assertRedirects(response, reverse("parents:signin"), fetch_redirect_response=False)

    @override_settings(RATE_LIMITS_ENABLED=True)
    def test_too_many_codes_are_refused(self):
        cache.clear()
        for _ in range(5):
            self.client.post(reverse("parents:signin"), {"phone": "08031112345"})
        response = self.client.post(reverse("parents:signin"), {"phone": "08031112345"})
        self.assertEqual(response.status_code, 429)
        cache.clear()

    def test_an_expired_code_is_refused(self):
        from .models import SignInCode

        with mock.patch("apps.parents.signin.secrets.randbelow", return_value=CODE):
            self.client.post(reverse("parents:signin"), {"phone": "08031112345"})
        SignInCode.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
        response = self.client.post(reverse("parents:signin"), {"code": str(CODE)})
        self.assertContains(response, "expired", status_code=400)

    def test_six_wrong_codes_burn_the_code(self):
        with mock.patch("apps.parents.signin.secrets.randbelow", return_value=CODE):
            self.client.post(reverse("parents:signin"), {"phone": "08031112345"})
        for _ in range(5):
            self.client.post(reverse("parents:signin"), {"code": "000000"})
        response = self.client.post(reverse("parents:signin"), {"code": str(CODE)})
        self.assertContains(response, "Too many wrong codes", status_code=400)

    def test_a_blocked_number_cannot_sign_in(self):
        ParentAccount.objects.create(phone="08031112345", is_active=False)
        with mock.patch("apps.parents.signin.secrets.randbelow", return_value=CODE):
            self.client.post(reverse("parents:signin"), {"phone": "08031112345"})
        response = self.client.post(reverse("parents:signin"), {"code": str(CODE)})
        self.assertContains(response, "can&#x27;t sign in", status_code=400)

    def test_next_outside_the_parent_app_is_ignored(self):
        with mock.patch("apps.parents.signin.secrets.randbelow", return_value=CODE):
            self.client.post(reverse("parents:signin"), {"phone": "08031112345"})
        response = self.client.post(
            reverse("parents:signin"), {"code": str(CODE), "next": "https://evil.example/"}
        )
        self.assertRedirects(response, reverse("parents:start"), fetch_redirect_response=False)
        # Signed in, the sign-in page moves on, and start leads to finding a school.
        response = self.client.get(reverse("parents:signin"))
        self.assertRedirects(response, reverse("parents:start"), fetch_redirect_response=False)
        response = self.client.get(reverse("parents:start"))
        self.assertRedirects(response, reverse("parents:find_school"), fetch_redirect_response=False)

    def test_start_sends_a_stranger_to_sign_in_and_a_parent_home(self):
        response = self.client.get(reverse("parents:start"))
        self.assertRedirects(response, reverse("parents:signin"), fetch_redirect_response=False)
        self.link_ejiro()
        response = self.client.get(reverse("parents:start"))
        self.assertRedirects(response, reverse("parents:home"), fetch_redirect_response=False)
        self.assertContains(self.client.get(reverse("parents:home")), "Ejiro")

    def test_signing_out_forgets_the_parent(self):
        self.link_ejiro()
        self.client.post(reverse("parents:signout"))
        self.assertNotIn("parent_account_id", self.client.session)

    def test_a_deactivated_parent_is_signed_out(self):
        parent = self.sign_in()
        ParentAccount.objects.filter(pk=parent.pk).update(is_active=False)
        response = self.client.get(reverse("parents:home"))
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("parent_account_id", self.client.session)

    def test_finding_needs_both_names_and_a_match(self):
        self.sign_in()
        url = reverse("parents:find_child", args=[self.school.slug])
        self.assertEqual(self.client.get(url).status_code, 200)
        response = self.client.post(url, {"parent_name": "Ngozi", "child_name": "Ejiro"})
        self.assertEqual(response.status_code, 400)
        response = self.client.post(url, {"parent_name": "Ngozi Okafor", "child_name": "Ada Okafor"})
        self.assertEqual(response.status_code, 404)
        closed = reverse("parents:find_child", args=[self.closed.slug])
        self.assertEqual(self.client.get(closed).status_code, 404)

    def test_schools_are_searched_by_name(self):
        self.sign_in()
        response = self.client.get(reverse("parents:find_school") + "?q=Heritage")
        self.assertContains(response, "Grace Heritage Academy")
        self.assertNotContains(response, "Grace Closed School")

    def test_confirm_without_a_search_goes_back(self):
        self.sign_in()
        url = reverse("parents:confirm", args=[self.school.slug])
        self.assertRedirects(self.client.get(url), reverse("parents:find_school"),
                             fetch_redirect_response=False)
        self.assertRedirects(self.client.post(url, {"digits": "345"}),
                             reverse("parents:find_school"), fetch_redirect_response=False)

    @override_settings(RATE_LIMITS_ENABLED=True)
    def test_guessing_digits_is_stopped(self):
        cache.clear()
        self.sign_in("08070000000")
        self.client.post(
            reverse("parents:find_child", args=[self.school.slug]),
            {"parent_name": "Ngozi Okafor", "child_name": "Ejiro Okafor"},
        )
        url = reverse("parents:confirm", args=[self.school.slug])
        for _ in range(5):
            self.client.post(url, {"digits": "999"})
        response = self.client.post(url, {"digits": "345"})
        self.assertEqual(response.status_code, 429)
        self.assertFalse(ParentLink.objects.exists())
        cache.clear()

    def test_the_method_page_only_opens_transfer(self):
        self.assertRedirects(self.client.get(reverse("parents:method")),
                             reverse("parents:start"), fetch_redirect_response=False)
        self.link_ejiro("08070000000")
        self.client.post(reverse("parents:fees", args=[self.school.slug]), {"mode": "full"})
        self.assertContains(self.client.get(reverse("parents:method")), "Bank transfer")
        response = self.client.post(reverse("parents:method"), {"method": "card"})
        self.assertRedirects(response, reverse("parents:method"), fetch_redirect_response=False)

    def test_a_future_date_is_refused(self):
        self.link_ejiro("08070000000")
        self.client.post(reverse("parents:fees", args=[self.school.slug]), {"mode": "full"})
        later = (timezone.localdate() + timedelta(days=3)).isoformat()
        response = self.client.post(reverse("parents:transfer"), {"date_paid": later})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(ParentPayment.objects.exists())

    def test_a_bad_slip_is_refused(self):
        self.link_ejiro("08070000000")
        self.client.post(reverse("parents:fees", args=[self.school.slug]), {"mode": "full"})
        slip = SimpleUploadedFile("slip.exe", b"MZ", content_type="application/octet-stream")
        response = self.client.post(reverse("parents:transfer"), {"slip": slip})
        self.assertEqual(response.status_code, 400)

    def test_a_part_payment_needs_an_amount(self):
        self.link_ejiro()
        response = self.client.post(
            reverse("parents:fees", args=[self.school.slug]), {"mode": "part", "amount": ""},
        )
        self.assertEqual(response.status_code, 400)

    def test_ticking_one_child_pays_only_that_child(self):
        self.link_ejiro()
        self.client.post(
            reverse("parents:fees", args=[self.school.slug]),
            {"mode": "full", "child": [str(self.chioma.pk)]},
        )
        response = self.client.get(reverse("parents:transfer"))
        self.assertContains(response, services.pay_code_for(self.chioma))

    def test_a_pay_code_page_forgets_on_reset(self):
        code = services.pay_code_for(self.ejiro)
        self.client.post(reverse("parents:paycode"), {"code": code})
        self.client.get(reverse("parents:paycode") + "?reset=1")
        self.assertNotIn("parent_code_student", self.client.session)
        response = self.client.post(reverse("parents:paycode"), {"continue": "1"})
        self.assertRedirects(response, reverse("parents:paycode"), fetch_redirect_response=False)

    def test_paying_by_code_in_full_is_not_a_part_payment(self):
        code = services.pay_code_for(self.ejiro)
        self.client.post(reverse("parents:paycode"), {"code": code})
        self.client.post(reverse("parents:paycode"), {"continue": "1", "amount": ""})
        self.client.post(reverse("parents:transfer"), {"payer_name": "Aunty Ese"})
        report = ParentPayment.objects.get()
        self.assertFalse(report.is_part)
        self.assertEqual(report.amount, D("50000"))

    def test_a_voided_payment_shows_on_the_receipt(self):
        self.link_ejiro("08070000000")
        self.client.post(reverse("parents:fees", args=[self.school.slug]), {"mode": "full"})
        response = self.client.post(reverse("parents:transfer"), {})
        report = ParentPayment.objects.get()
        Payment.all_objects.filter(parent_reports=report).update(status=PaymentStatus.VOID)
        self.assertEqual(report.status, "void")
        self.assertEqual(self.client.get(response.url).status_code, 200)
        # The home page lists the report.
        self.assertContains(self.client.get(reverse("parents:home")), report.reference)

    def test_pay_codes_are_read_loosely(self):
        code = services.pay_code_for(self.ejiro)
        self.assertEqual(services.student_for_code(code.replace("-", " ").lower()), self.ejiro)
        self.assertIsNone(services.student_for_code(""))

    def test_the_owner_picks_a_class_for_pay_codes(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("parent_app:pay_codes") + f"?class={self.p4.pk}")
        self.assertContains(response, services.pay_code_for(self.chioma))
        response = self.client.post(reverse("parent_app:index"), {"split_rule": "nonsense"})
        self.assertEqual(services.split_rule_for(self.school), SplitRule.PROPORTIONAL)


class PayCodePrefixTests(ParentAppTestCase):
    def test_pay_codes_start_cd(self):
        self.assertRegex(services.pay_code_for(self.ejiro), r"^CD-[23456789A-Z]{5}$")

    def test_a_bare_code_starting_cd_is_not_cut_short(self):
        self.assertEqual(services.normalise_code("CDK7M"), "CD-CDK7M")
        self.assertEqual(services.normalise_code("cd cdk7m"), "CD-CDK7M")
        self.assertEqual(services.normalise_code("CD-4F7K2"), "CD-4F7K2")
