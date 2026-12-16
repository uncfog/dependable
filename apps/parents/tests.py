"""The parent pay flow: pick the school, type the pay code, pay, the receipt, and
the bursar's check. Also the payment maths (part payments, the proportional family
split, the school's fee order), pay-code matching and the rate limits."""

from __future__ import annotations

from decimal import Decimal
from html import unescape
from types import SimpleNamespace

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.academics.models import Class, Level
from apps.accounts.models import User
from apps.audit.models import AuditEvent
from apps.core.roles import Role
from apps.fees.models import FeeComponent, FeeStructure, Term, TermSequence
from apps.notifications.models import Notification
from apps.payments import allocation
from apps.payments.models import Payment, PaymentSource, PaymentStatus
from apps.schools.models import Branch, School, SchoolModule
from apps.students.models import Sex, Student

from . import matching, services, views
from .models import (
    CODE_ALPHABET,
    LEGACY_CODE_LENGTH,
    PAY_CODE_LENGTH,
    NumberRequest,
    NumberRequestStatus,
    ParentPayment,
    PayCode,
    new_pay_code_body,
)

D = Decimal


def child(pk, owed):
    return allocation.SplitChild(student=SimpleNamespace(pk=pk, full_name=f"C{pk}"), owed=D(owed))


# ===========================================================================
# Payment maths, with no database
# ===========================================================================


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


class FeeOrderTests(SimpleTestCase):
    """The school sets the order fees are paid in; a part payment fills them in turn."""

    ITEMS = [("School fees", D("100000")), ("Books", D("30000")), ("Uniform", D("20000"))]

    def states(self, lines):
        return [(line.name, line.state, line.after) for line in lines]

    def test_a_part_payment_settles_the_first_items_first(self):
        lines = services.order_fees(self.ITEMS, already=D("0"), paying=D("115000"))
        self.assertEqual(self.states(lines), [
            ("School fees", "now", D("100000")),
            ("Books", "part", D("15000")),
            ("Uniform", "due", D("0")),
        ])
        self.assertEqual(lines[1].this_payment, D("15000"))

    def test_money_already_paid_counts_first(self):
        lines = services.order_fees(self.ITEMS, already=D("100000"), paying=D("40000"))
        self.assertEqual(self.states(lines), [
            ("School fees", "paid", D("100000")),
            ("Books", "now", D("30000")),
            ("Uniform", "part", D("10000")),
        ])

    def test_never_more_than_an_item_and_zero_items_are_skipped(self):
        lines = services.order_fees(
            [("Tuition", D("50")), ("Nothing", D("0"))], already=D("0"), paying=D("80"),
        )
        self.assertEqual(self.states(lines), [("Tuition", "now", D("50"))])

    def fake_child(self, *, arrears="0", adjustment="0", paid="0", pending="0"):
        position = SimpleNamespace(
            arrears=D(arrears), adjustment=D(adjustment), paid=D(paid),
        )
        components = [SimpleNamespace(name=n, amount=a) for n, a in self.ITEMS]
        return SimpleNamespace(position=position, components=components, pending=D(pending))

    def test_earlier_terms_come_before_this_terms_items(self):
        items = services.fee_items(self.fake_child(arrears="5000"))
        self.assertEqual(items[0], ("Owed from earlier terms", D("5000")))
        self.assertEqual([name for name, _ in items[1:]], ["School fees", "Books", "Uniform"])

    def test_a_discount_comes_off_the_last_items(self):
        items = services.fee_items(self.fake_child(adjustment="-25000"))
        self.assertEqual(items, [("School fees", D("100000")), ("Books", D("25000"))])

    def test_extra_charges_come_last(self):
        items = services.fee_items(self.fake_child(adjustment="7000"))
        self.assertEqual(items[-1], ("Extra charges", D("7000")))

    def test_money_waiting_for_a_check_counts_as_on_its_way(self):
        lines = services.fee_lines(self.fake_child(paid="90000", pending="10000"), D("5000"))
        self.assertEqual(lines[0].state, "paid")
        self.assertEqual(lines[1].after, D("5000"))


class PayCodeFormatTests(SimpleTestCase):
    def test_new_codes_are_seven_characters_never_starting_cd(self):
        for _ in range(300):
            body = new_pay_code_body()
            self.assertEqual(len(body), PAY_CODE_LENGTH)
            self.assertFalse(body.startswith("CD"))
            self.assertTrue(set(body) <= set(CODE_ALPHABET))

    def test_codes_are_random_not_a_sequence(self):
        bodies = {new_pay_code_body() for _ in range(200)}
        self.assertEqual(len(bodies), 200)

    def test_case_spaces_dashes_and_the_prefix_are_ignored(self):
        for typed in ("CD-4F7K2XQ", "cd-4f7k2xq", "cd 4f7k 2xq", "4F7K-2XQ", " 4f7k2xq ", "CD.4F7K2XQ"):
            with self.subTest(typed=typed):
                self.assertEqual(services.normalise_code(typed), "CD-4F7K2XQ")

    def test_older_five_character_codes_still_read(self):
        self.assertEqual(services.normalise_code("cd-4f7k2"), "CD-4F7K2")
        self.assertEqual(services.normalise_code("4F7K2"), "CD-4F7K2")
        # An old code that itself starts "CD", typed with or without its prefix.
        self.assertEqual(services.normalise_code("CDK7M"), "CD-CDK7M")
        self.assertEqual(services.normalise_code("cd cdk7m"), "CD-CDK7M")

    def test_wrong_lengths_read_as_nothing(self):
        for typed in ("", "ABC", "CD-ABCDEFGHIJ", "123456"):
            with self.subTest(typed=typed):
                self.assertEqual(services.normalise_code(typed), "")
        self.assertEqual(LEGACY_CODE_LENGTH, 5)


class ReceiptWordingTests(SimpleTestCase):
    WORDS = {"term": "First term", "session": "2026/2027"}

    def wording(self, status, cleared, names=("Ada Eze",)):
        return views.receipt_wording(
            status=status, names=list(names), amount=D("50000"), words=self.WORDS, cleared=cleared,
        )

    def test_confirmed_full_payment_uses_the_owners_words(self):
        self.assertEqual(self.wording("confirmed", True), (
            "Payment received",
            "Ada Eze's first term fees for the 2026/2027 session are paid.",
        ))

    def test_pending_is_never_shown_as_received(self):
        title, line = self.wording("pending", True)
        self.assertEqual(title, "Transfer sent to the school")
        self.assertEqual(
            line, "Once the school confirms it, Ada Eze's first term fees for the 2026/2027 "
                  "session are paid.",
        )

    def test_part_payment(self):
        self.assertEqual(self.wording("confirmed", False), (
            "Part payment received", "₦50,000 is recorded against Ada Eze's name.",
        ))
        self.assertEqual(self.wording("pending", False)[0], "Transfer sent to the school")

    def test_two_children_and_a_void(self):
        self.assertIn("Ada Eze and Tobi Eze's", self.wording("confirmed", True, ("Ada Eze", "Tobi Eze"))[1])
        self.assertEqual(self.wording("void", True)[0], "The school couldn't find this transfer")


# ===========================================================================
# The flow
# ===========================================================================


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
        cls.ejiro = cls.student("GH/1", "Ejiro", "Okafor")
        cls.chioma = cls.student("GH/2", "Chioma", "Okafor")
        cls.other = cls.student("GH/3", "Tunde", "Bello")
        cls.bursar = User.objects.create_user(
            "gh.bursar", password="pw", role=Role.BURSAR, school=cls.school, branch=cls.branch
        )
        cls.owner = User.objects.create_user(
            "gh.owner", password="pw", role=Role.SCHOOL_OWNER, school=cls.school
        )
        # Another school, with its own child and code.
        cls.elsewhere = School.all_objects.create(
            name="Hilltop College", bank_name="GTBank", bank_account_number="5555555555",
            bank_verified_at=timezone.now(),
        )
        other_branch = Branch.all_objects.create(school=cls.elsewhere, name="Main")
        other_class = Class.all_objects.create(
            branch=other_branch, name="JSS 1", level=Level.JUNIOR_SECONDARY, year_in_level=1
        )
        cls.stranger = Student.all_objects.create(
            branch=other_branch, school_class=other_class, admission_number="HC/1",
            first_name="Amaka", last_name="Obi", sex=Sex.FEMALE,
        )

    @classmethod
    def student(cls, number, first, last):
        return Student.all_objects.create(
            branch=cls.branch, school_class=cls.p4, admission_number=number,
            first_name=first, last_name=last, sex=Sex.FEMALE,
            parent_name="Ngozi Okafor", parent_phone="08031112345",
        )

    def code_of(self, student):
        return services.pay_code_for(student)

    def enter(self, student, school=None):
        school = school or self.school
        return self.client.post(
            reverse("parents:school", args=[school.slug]), {"code": self.code_of(student)},
        )

    def pay(self, amount, name="Ngozi Okafor", phone="0803 111 2345", **extra):
        return self.client.post(reverse("parents:pay"), {
            "amount": amount, "payer_name": name, "payer_phone": phone, **extra,
        })


class PickSchoolTests(ParentAppTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.unverified = School.all_objects.create(
            name="Grace Unverified College", bank_name="Zenith Bank",
            bank_account_number="0987654321",
        )

    def test_real_schools_are_listed_and_searchable(self):
        response = self.client.get(reverse("parents:find_school"))
        self.assertContains(response, "Pick your child's school")
        self.assertContains(response, reverse("parents:school", args=[self.school.slug]))
        response = self.client.get(reverse("parents:find_school"), {"q": "hilltop"})
        self.assertEqual(response.context["schools"], [self.elsewhere])

    def test_an_unverified_school_is_listed_with_no_link_and_cannot_be_paid(self):
        response = self.client.get(reverse("parents:find_school"), {"q": "grace"})
        self.assertIn(self.unverified, response.context["waiting_schools"])
        self.assertNotContains(response, reverse("parents:school", args=[self.unverified.slug]))
        self.assertEqual(
            self.client.get(reverse("parents:school", args=[self.unverified.slug])).status_code, 404,
        )

    def test_no_match_shows_not_on_schoolcord_yet_with_whatsapp(self):
        response = self.client.get(reverse("parents:find_school"), {"q": "zzz nowhere"})
        self.assertTrue(response.context["not_found"])
        html = response.content.decode()
        card = html[html.index("data-school-none"):]
        self.assertNotIn("hidden", card[:card.index(">")])
        self.assertIn("Not on SchoolCord yet?", card)
        self.assertIn("https://wa.me/2348135513401", card)

    def test_a_school_that_switches_it_off_is_not_listed(self):
        SchoolModule.all_objects.filter(school=self.school, key="parents").update(enabled=False)
        self.assertNotIn(self.school, services.schools_for_parents("grace"))


class PayCodeEntryTests(ParentAppTestCase):
    def test_nothing_about_any_child_shows_before_a_code(self):
        html = self.client.get(reverse("parents:school", args=[self.school.slug])).content.decode()
        for name in ("Ejiro", "Chioma", "Tunde", "Okafor", "Bello"):
            self.assertNotIn(name, html)
        self.assertIn("csrfmiddlewaretoken", html)

    def test_a_code_typed_any_way_opens_that_child_only(self):
        code = self.code_of(self.ejiro).replace("-", " ").lower()
        response = self.client.post(reverse("parents:school", args=[self.school.slug]), {"code": code})
        self.assertRedirects(response, reverse("parents:pay"))
        html = self.client.get(reverse("parents:pay")).content.decode()
        self.assertIn("Ejiro Okafor", html)
        self.assertIn("Primary 4", html)
        self.assertNotIn("Chioma", html)
        self.assertNotIn("Tunde", html)

    def test_a_wrong_code_says_so(self):
        response = self.client.post(
            reverse("parents:school", args=[self.school.slug]), {"code": "CD-ZZZZZZZ"},
        )
        self.assertEqual(response.status_code, 404)
        self.assertIn(
            "We couldn't find that code. Check your child's fee slip or ask the school office.",
            unescape(response.content.decode()),
        )

    def test_another_schools_code_reads_as_wrong_and_says_nothing_of_it(self):
        response = self.enter(self.stranger)
        self.assertEqual(response.status_code, 404)
        self.assertNotContains(response, "Amaka", status_code=404)
        self.assertNotContains(response, "Hilltop", status_code=404)

    def test_a_code_without_a_school_finds_its_school(self):
        response = self.client.post(reverse("parents:paycode"), {"code": self.code_of(self.stranger)})
        self.assertRedirects(response, reverse("parents:pay"))
        self.assertContains(self.client.get(reverse("parents:pay")), "5555555555")

    def test_a_code_at_an_unverified_school_says_why(self):
        School.all_objects.filter(pk=self.elsewhere.pk).update(bank_verified_at=None)
        response = self.client.post(reverse("parents:paycode"), {"code": self.code_of(self.stranger)})
        self.assertContains(response, "not taking payments", status_code=409)

    def test_a_child_who_left_is_not_found(self):
        code = self.code_of(self.other)
        Student.all_objects.filter(pk=self.other.pk).update(status="withdrawn")
        response = self.client.post(reverse("parents:school", args=[self.school.slug]), {"code": code})
        self.assertEqual(response.status_code, 404)


@override_settings(RATE_LIMITS_ENABLED=True)
class PhoneLookupTests(ParentAppTestCase):
    """Finding a child by the parent's phone number and the child's first name."""

    def setUp(self):
        cache.clear()
        # Tunde is another family's child, on another number.
        Student.all_objects.filter(pk=self.other.pk).update(parent_phone="08099990000")

    def tearDown(self):
        cache.clear()

    def find(self, phone="0803 111 2345", first_name="Ejiro", client=None, ip="10.0.0.1"):
        client = client or self.client
        return client.post(
            reverse("parents:school", args=[self.school.slug]),
            {"how": "phone", "phone": phone, "first_name": first_name}, REMOTE_ADDR=ip,
        )

    def test_the_school_page_asks_for_the_phone_first(self):
        response = self.client.get(reverse("parents:school", args=[self.school.slug]))
        self.assertContains(response, "Find your child")
        self.assertContains(response, 'name="phone"')
        self.assertContains(response, 'name="first_name"')
        self.assertContains(response, "Use a pay code instead")
        coded = self.client.get(reverse("parents:school", args=[self.school.slug]), {"with": "code"})
        self.assertContains(coded, 'name="code"')
        self.assertContains(coded, "Use your phone number instead")

    def test_phone_and_first_name_find_the_child_and_their_brothers_and_sisters(self):
        response = self.find(phone="+234 803 111 2345", first_name="ejiro")
        self.assertRedirects(response, reverse("parents:pay"))
        html = self.client.get(reverse("parents:pay")).content.decode()
        self.assertIn("Ejiro Okafor", html)
        self.assertIn("Chioma Okafor", html)
        self.assertNotIn("Tunde", html)
        # The number fills the pay screen's phone field.
        self.assertIn('value="+234 803 111 2345"', html)

    def test_a_brother_or_sister_who_owes_nothing_stays_off(self):
        Payment.all_objects.create(
            school=self.school, branch=self.branch, student=self.chioma, term=self.term,
            amount=D("50000"), status=PaymentStatus.CONFIRMED,
        )
        self.find(first_name="Ejiro")
        _, children = views.basket(SimpleNamespace(session=self.client.session))
        self.assertEqual(children, [self.ejiro])
        # Asked for by name, a paid-up child still opens.
        self.find(first_name="Chioma")
        _, children = views.basket(SimpleNamespace(session=self.client.session))
        self.assertIn(self.chioma, children)

    def test_the_child_found_comes_first(self):
        self.find(first_name="Chioma")
        _, children = views.basket(SimpleNamespace(session=self.client.session))
        self.assertEqual(children[0], self.chioma)

    def test_the_second_number_on_file_counts(self):
        Student.all_objects.filter(pk=self.other.pk).update(parent_phone_alt="0812 000 1111")
        response = self.find(phone="08120001111", first_name="Tunde")
        self.assertRedirects(response, reverse("parents:pay"))

    def test_the_number_alone_shows_nothing(self):
        response = self.find(first_name="Wrong")
        self.assertEqual(response.status_code, 404)
        html = unescape(response.content.decode())
        self.assertIn("We couldn't find your child with that number and name.", html)
        for name in ("Ejiro", "Chioma", "Okafor"):
            self.assertNotIn(name, html)

    def test_a_name_with_the_wrong_number_shows_nothing(self):
        self.assertEqual(self.find(phone="08099990000", first_name="Ejiro").status_code, 404)

    def test_another_schools_child_is_not_found_here(self):
        Student.all_objects.filter(pk=self.stranger.pk).update(parent_phone="08077776666")
        self.assertEqual(self.find(phone="08077776666", first_name="Amaka").status_code, 404)

    def test_a_child_who_left_is_not_found(self):
        Student.all_objects.filter(pk=self.ejiro.pk).update(status="withdrawn")
        self.assertEqual(self.find().status_code, 404)

    def test_a_number_that_is_not_one_says_so(self):
        response = self.find(phone="12345")
        self.assertContains(response, "Enter a phone number like", status_code=400)

    def test_names_cannot_be_guessed_against_one_number(self):
        for attempt in range(8):
            self.assertEqual(
                self.find(first_name=f"Guess{attempt}", client=Client(), ip=f"10.1.0.{attempt}").status_code,
                404,
            )
        # A ninth try at that number is refused, from anywhere, even with the right name.
        self.assertEqual(self.find(client=Client(), ip="10.2.0.1").status_code, 429)

    def test_it_counts_against_the_visits_limit_too(self):
        for _ in range(10):
            self.find(phone=f"080{_:08d}", first_name="X")
        self.assertEqual(self.find().status_code, 429)


class PayingTests(ParentAppTestCase):
    def test_the_pay_screen_reads_the_schools_own_bank_details(self):
        self.enter(self.ejiro)
        html = self.client.get(reverse("parents:pay")).content.decode()
        for text in ("1234567890", "Zenith Bank", "Grace Heritage Academy", self.code_of(self.ejiro),
                     "₦50,000", "First term", "2026/2027 session", "I've made the transfer",
                     "Part payments are allowed. The school decides which fees are paid first."):
            with self.subTest(text=text):
                self.assertIn(text, html)
        School.all_objects.filter(pk=self.school.pk).update(bank_account_number="1111111111")
        self.assertContains(self.client.get(reverse("parents:pay")), "1111111111")

    def test_paying_in_full_waits_for_the_bursar_then_counts(self):
        self.enter(self.ejiro)
        response = self.pay("50000")
        report = ParentPayment.objects.get()
        self.assertRedirects(response, reverse("parents:receipt", args=[report.reference]))
        payment = report.child_payments().get()
        self.assertEqual(
            (payment.amount, payment.status, payment.source, payment.reference),
            (D("50000"), PaymentStatus.PENDING, PaymentSource.PARENT, self.code_of(self.ejiro)),
        )
        self.assertEqual((report.payer_name, report.payer_phone), ("Ngozi Okafor", "08031112345"))

        receipt = self.client.get(response.url).content.decode()
        self.assertIn("Transfer sent to the school", receipt)
        self.assertNotIn("Payment received", receipt)

        # The bursar is told who sent what, to whose account, for whom.
        titles = [n.title for n in Notification.objects.filter(recipient=self.bursar)]
        self.assertIn(
            "Ngozi Okafor sent ₦50,000 to Grace Heritage Academy's account for Ejiro Okafor", titles,
        )

        payment.confirm(by=self.bursar)
        receipt = unescape(self.client.get(response.url).content.decode())
        self.assertIn("Payment received", receipt)
        self.assertIn("Ejiro Okafor's first term fees for the 2026/2027 session are paid.", receipt)

    def test_a_part_payment_settles_the_schools_first_items(self):
        self.enter(self.ejiro)
        response = self.pay("45000")
        receipt = self.client.get(response.url)
        self.assertContains(receipt, "Once the school confirms it, ₦45,000 is recorded")
        lines = receipt.context["rows"][0]["lines"]
        self.assertEqual([(line.name, line.after) for line in lines],
                         [("Tuition", D("40000")), ("Books", D("5000"))])

    def test_amounts_are_checked_on_the_server(self):
        self.enter(self.ejiro)
        for amount, message in (("0", "Enter an amount to pay."),
                                ("", "Enter an amount to pay."),
                                ("-500", "Enter an amount to pay."),
                                ("50001", "Enter an amount between ₦1 and ₦50,000.")):
            with self.subTest(amount=amount):
                response = self.pay(amount)
                self.assertContains(response, message, status_code=400)
        self.assertFalse(ParentPayment.objects.exists())

    def test_money_waiting_for_a_check_lowers_what_can_be_paid(self):
        self.enter(self.ejiro)
        self.pay("30000")
        self.enter(self.ejiro)
        response = self.pay("30000")
        self.assertContains(response, "Enter an amount between ₦1 and ₦20,000.", status_code=400)

    def test_name_and_phone_are_needed(self):
        self.enter(self.ejiro)
        self.assertContains(self.pay("100", name=""), "Enter your name and phone number", status_code=400)
        self.assertContains(self.pay("100", phone="12"), "Enter a Nigerian phone number", status_code=400)
        self.assertFalse(ParentPayment.objects.exists())

    def test_a_family_pays_together_split_in_proportion(self):
        Payment.all_objects.create(
            student=self.chioma, term=self.term, amount=D("30000"),
            date_paid=timezone.localdate(), status=PaymentStatus.CONFIRMED,
        )
        self.enter(self.ejiro)
        response = self.client.post(reverse("parents:pay"), {"action": "add"})
        self.assertRedirects(response, reverse("parents:school", args=[self.school.slug]))
        self.enter(self.chioma)
        html = self.client.get(reverse("parents:pay")).content.decode()
        self.assertIn("Ejiro Okafor", html)
        self.assertIn("Chioma Okafor", html)
        self.assertIn("PP-", html)  # one reference for the one transfer

        # Owed: Ejiro 50,000, Chioma 20,000. Pay 35,000: 25,000 and 10,000.
        response = self.pay("35000")
        report = ParentPayment.objects.get()
        shares = {p.student_id: p.amount for p in report.child_payments()}
        self.assertEqual(shares, {self.ejiro.pk: D("25000"), self.chioma.pk: D("10000")})
        self.assertTrue(report.reference.startswith("PP-"))
        self.assertTrue(report.is_part)

    def test_a_family_cannot_pay_more_than_they_owe_together(self):
        self.enter(self.ejiro)
        self.enter(self.chioma)
        self.assertContains(self.pay("100001"), "between ₦1 and ₦100,000", status_code=400)

    def test_a_child_can_be_taken_off_the_list(self):
        self.enter(self.ejiro)
        self.enter(self.chioma)
        self.client.post(reverse("parents:pay"), {"action": f"remove:{self.chioma.pk}"})
        self.assertNotContains(self.client.get(reverse("parents:pay")), "Chioma")

    def test_a_code_from_another_school_starts_a_new_list(self):
        self.enter(self.ejiro)
        self.client.post(reverse("parents:paycode"), {"code": self.code_of(self.stranger)})
        html = self.client.get(reverse("parents:pay")).content.decode()
        self.assertIn("Amaka Obi", html)
        self.assertNotIn("Ejiro", html)

    def test_a_slip_is_kept_and_a_bad_one_refused(self):
        self.enter(self.ejiro)
        bad = SimpleUploadedFile("x.exe", b"MZ", content_type="application/octet-stream")
        self.assertEqual(self.pay("100", slip=bad).status_code, 400)
        png = SimpleUploadedFile("slip.png", b"\x89PNG\r\n\x1a\n" + b"0" * 64, content_type="image/png")
        self.pay("100", slip=png)
        self.assertTrue(ParentPayment.objects.get().child_payments().get().receipt)

    def test_a_receipt_is_only_for_whoever_paid(self):
        self.enter(self.ejiro)
        response = self.pay("100")
        self.assertEqual(Client().get(response.url).status_code, 404)

    def test_a_voided_payment_shows_on_the_receipt(self):
        self.enter(self.ejiro)
        response = self.pay("100")
        report = ParentPayment.objects.get()
        Payment.all_objects.filter(parent_reports=report).update(status=PaymentStatus.VOID)
        self.assertIn("couldn't find this transfer",
                      unescape(self.client.get(response.url).content.decode()))

    def test_forms_need_csrf(self):
        client = Client(enforce_csrf_checks=True)
        response = client.post(reverse("parents:school", args=[self.school.slug]),
                               {"code": self.code_of(self.ejiro)})
        self.assertEqual(response.status_code, 403)
        response = client.post(reverse("parents:pay"), {"amount": "1"})
        self.assertEqual(response.status_code, 403)

    def test_the_pay_page_with_no_codes_goes_back(self):
        self.assertRedirects(self.client.get(reverse("parents:pay")), reverse("parents:find_school"))


@override_settings(RATE_LIMITS_ENABLED=True)
class RateLimitTests(ParentAppTestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def wrong(self, client=None, ip="10.0.0.1"):
        client = client or self.client
        return client.post(reverse("parents:school", args=[self.school.slug]),
                           {"code": "CD-ZZZZZZZ"}, REMOTE_ADDR=ip)

    def test_one_visit_gets_ten_tries_then_waits(self):
        for _ in range(10):
            self.assertEqual(self.wrong().status_code, 404)
        self.assertEqual(self.wrong().status_code, 429)
        # Even a right code is refused while the visit is blocked.
        self.assertEqual(self.enter(self.ejiro).status_code, 429)

    def test_one_address_gets_thirty_tries_across_visits(self):
        for _ in range(30):
            self.assertEqual(self.wrong(client=Client()).status_code, 404)
        self.assertEqual(self.wrong(client=Client()).status_code, 429)
        self.assertEqual(self.wrong(client=Client(), ip="10.0.0.2").status_code, 404)

    def test_once_a_phone_is_given_it_is_counted_too(self):
        phone = "08031112345"
        self.enter(self.ejiro)
        self.client.post(reverse("parents:pay"), {"action": "add", "payer_name": "N", "payer_phone": phone})
        from . import signin

        for _ in range(15):
            signin.PAYCODE_PHONE.hit(phone)
        self.assertEqual(self.wrong(ip="10.9.9.9").status_code, 429)

    def test_reports_are_limited_per_phone(self):
        from . import signin

        self.enter(self.ejiro)
        for _ in range(10):
            signin.REPORT_PHONE.hit("08031112345")
        self.assertContains(self.pay("100"), "Too many payments", status_code=429)


class OldAddressTests(ParentAppTestCase):
    def test_old_parent_paths_redirect_to_the_new_flow(self):
        find = reverse("parents:find_school")
        school = reverse("parents:school", args=[self.school.slug])
        for path, target in (
            ("/parents/", find),
            ("/parents/sign-in/", find),
            ("/parents/home/", find),
            ("/parents/sign-out/", find),
            (f"/parents/schools/{self.school.slug}/confirm/", school),
            (f"/parents/pay/{self.school.slug}/", school),
            ("/parents/pay/method/", reverse("parents:pay")),
            ("/parents/pay/transfer/", reverse("parents:pay")),
        ):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.url, target)


class MatchingTests(ParentAppTestCase):
    def test_a_pay_code_is_found_in_a_mangled_narration(self):
        code = self.code_of(self.ejiro)
        narration = f"TRF FRM NGOZI/{code.replace('-', '').lower()} school fees"
        match = matching.match_narration(self.school, narration)
        self.assertEqual(match.pay_code.student, self.ejiro)

    def test_a_family_reference_is_found(self):
        self.enter(self.ejiro)
        self.enter(self.chioma)
        self.pay("100")
        report = ParentPayment.objects.get()
        match = matching.match_narration(self.school, f"fees {report.reference.replace('-', ' ')}")
        self.assertEqual(match.report, report)

    def test_another_schools_code_or_nothing_matches_nothing(self):
        self.assertIsNone(matching.match_narration(self.school, self.code_of(self.stranger)))
        self.assertIsNone(matching.match_narration(self.school, "school fees"))
        self.assertIsNone(matching.match_narration(self.school, ""))

    def test_the_narration_is_the_code_for_one_child(self):
        narration = matching.narration_for([self.ejiro])
        self.assertEqual((narration.text, narration.kind), (self.code_of(self.ejiro), "pay_code"))


class PayCodeStorageTests(ParentAppTestCase):
    def test_codes_are_unique_and_kept(self):
        first = self.code_of(self.ejiro)
        self.assertEqual(self.code_of(self.ejiro), first)
        self.assertRegex(first, r"^CD-[23456789A-HJ-NP-Z]{7}$")
        self.assertNotEqual(first, self.code_of(self.chioma))
        self.assertEqual(PayCode.objects.count(), 2)

    def test_an_older_five_character_code_still_works(self):
        PayCode.objects.create(student=self.other, code="CD-4F7K2")
        response = self.client.post(
            reverse("parents:school", args=[self.school.slug]), {"code": "cd 4f7k2"},
        )
        self.assertRedirects(response, reverse("parents:pay"))


class StaffSideTests(ParentAppTestCase):
    def test_the_bursar_reads_the_page_and_the_pay_codes(self):
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("parent_app:index"))
        self.assertContains(response, "How parent payments are applied")
        self.assertContains(response, "in proportion to what each owes")
        response = self.client.get(reverse("parent_app:pay_codes"))
        self.assertContains(response, self.code_of(self.ejiro))

    def test_switched_off_the_page_is_closed(self):
        SchoolModule.all_objects.filter(school=self.school).update(enabled=False)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("parent_app:index")).status_code, 403)

    def test_the_student_profile_shows_the_pay_code(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.ejiro.get_absolute_url())
        self.assertContains(response, self.code_of(self.ejiro))

    def test_another_schools_staff_cannot_read_these_codes(self):
        outsider = User.objects.create_user(
            "hc.owner", password="pw", role=Role.SCHOOL_OWNER, school=self.elsewhere,
        )
        self.client.force_login(outsider)
        response = self.client.get(reverse("parent_app:pay_codes") + f"?class={self.p4.pk}")
        self.assertNotContains(response, self.code_of(self.ejiro), status_code=response.status_code)


class PayCodeDisplayTests(ParentAppTestCase):
    """Fix 12: a pay code is one unbroken, monospaced piece wherever staff read it."""

    def test_codes_use_the_pay_code_style_and_phones_drop_the_admission_column(self):
        self.client.force_login(self.bursar)
        code = self.code_of(self.ejiro)
        response = self.client.get(reverse("parent_app:pay_codes") + f"?class={self.p4.pk}")
        self.assertContains(response, f'<span class="pay-code">{code}</span>', html=False)
        self.assertContains(response, 'max-sm:hidden print:table-cell">Admission no.')
        profile = self.client.get(self.ejiro.get_absolute_url())
        self.assertContains(profile, f'class="pay-code', count=2)

    def test_the_print_rules_keep_codes_whole_and_hide_the_app_shell(self):
        from pathlib import Path

        from django.conf import settings as dj

        css = (Path(dj.BASE_DIR) / "assets" / "app.css").read_text()
        rule = css[css.index(".pay-code {"):]
        self.assertIn("white-space: nowrap", rule[:400])
        self.assertIn("var(--font-mono)", rule[:400])
        self.assertIn("[data-noprint] { display: none !important; }", css)


@override_settings(PUBLIC_BASE_URL="https://www.schoolcord.test")
class ShareWithParentsTests(ParentAppTestCase):
    """/parent-app/: links on the site's real address, Copy, WhatsApp and a poster."""

    def test_links_use_the_site_address_never_the_request_host(self):
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("parent_app:index"), HTTP_HOST="preview.up.railway.app")
        school_link = "https://www.schoolcord.test" + reverse("parents:school", args=[self.school.slug])
        self.assertContains(response, f'data-copy="{school_link}"')
        self.assertContains(response, "https://www.schoolcord.test" + reverse("parents:find_school"))
        self.assertNotContains(response, "railway.app")

    def test_each_link_has_a_whatsapp_message(self):
        from urllib.parse import parse_qs, urlparse

        from . import staff_views

        self.client.force_login(self.bursar)
        response = self.client.get(reverse("parent_app:index"))
        self.assertContains(response, "Send to parents on WhatsApp", count=2)
        link = staff_views.share_links(self.school)[0]
        self.assertTrue(link["whatsapp"].startswith("https://wa.me/?text="))
        text = parse_qs(urlparse(link["whatsapp"]).query)["text"][0]
        self.assertEqual(
            text,
            f"You can now pay {self.school.name}'s school fees from home: {link['url']}. "
            "Find your child with the phone number the school has for you.",
        )

    def test_the_poster_has_the_link_a_qr_code_and_three_steps(self):
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("parent_app:poster"))
        self.assertContains(response, "Pay school fees from home")
        self.assertContains(response, self.school.name)
        self.assertContains(response, "www.schoolcord.test" + reverse("parents:school", args=[self.school.slug]))
        self.assertContains(response, "<svg")
        self.assertContains(response, 'class="poster-step-n"', count=3)
        index = self.client.get(reverse("parent_app:index"))
        self.assertContains(index, reverse("parent_app:poster"))

    @override_settings(PUBLIC_BASE_URL="")
    def test_without_a_site_address_it_says_so_and_offers_no_whatsapp(self):
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("parent_app:index"))
        # Says so in the school's words, never the server setting's name.
        self.assertContains(response, "These links aren't ready yet")
        self.assertNotContains(response, "PUBLIC_BASE_URL")
        self.assertNotContains(response, "wa.me")
        self.assertNotContains(response, reverse("parent_app:poster"))
        self.assertNotContains(self.client.get(reverse("parent_app:poster")), "<svg")

    def test_staff_without_the_parent_app_cannot_print_the_poster(self):
        SchoolModule.all_objects.filter(school=self.school).update(enabled=False)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("parent_app:poster")).status_code, 403)


class NotInTheBankTests(ParentAppTestCase):
    """Pending receipts' "Not in the bank": the parent is told, with the reason."""

    def reported(self, amount="50000"):
        self.enter(self.ejiro)
        response = self.pay(amount)
        report = ParentPayment.objects.get()
        return response.url, report, report.child_payments().get()

    def test_the_bursar_turns_it_down_and_the_parent_sees_why(self):
        receipt_url, report, payment = self.reported()
        parent = self.client
        staff = Client()
        staff.force_login(self.bursar)
        response = staff.post(
            reverse("payments:not_in_bank", args=[payment.pk]),
            {"reason": "No transfer of this amount on 14 Dec"},
        )
        self.assertRedirects(response, reverse("payments:pending"))
        payment.refresh_from_db()
        self.assertEqual(payment.status, PaymentStatus.VOID)
        self.assertEqual(payment.voided_by, self.bursar)
        self.assertEqual(payment.void_reason, "No transfer of this amount on 14 Dec")

        receipt = unescape(parent.get(receipt_url).content.decode())
        self.assertIn(
            "The school couldn't find this payment: No transfer of this amount on 14 Dec", receipt,
        )
        self.assertTrue(
            AuditEvent.all_objects.filter(action="payment.voided", target_id=str(payment.pk)).exists()
        )

    def test_a_reason_is_needed(self):
        _url, _report, payment = self.reported()
        staff = Client()
        staff.force_login(self.bursar)
        staff.post(reverse("payments:not_in_bank", args=[payment.pk]), {"reason": "  "})
        payment.refresh_from_db()
        self.assertEqual(payment.status, PaymentStatus.PENDING)

    def test_confirmed_money_is_not_turned_down_here(self):
        _url, _report, payment = self.reported()
        payment.confirm(by=self.bursar)
        staff = Client()
        staff.force_login(self.bursar)
        staff.post(reverse("payments:not_in_bank", args=[payment.pk]), {"reason": "Gone"})
        payment.refresh_from_db()
        self.assertEqual(payment.status, PaymentStatus.CONFIRMED)

    def test_the_queue_offers_found_it_and_not_in_the_bank(self):
        _url, _report, payment = self.reported()
        staff = Client()
        staff.force_login(self.bursar)
        response = staff.get(reverse("payments:pending"))
        self.assertContains(response, "Find each one in the school's bank account, then tap Found it.")
        self.assertContains(response, "Found it")
        self.assertContains(response, "Not in the bank")
        self.assertContains(response, "From Ngozi Okafor (parent app)")
        self.assertContains(response, "No slip")
        self.assertContains(response, reverse("payments:payment_update", args=[payment.pk]))

    def test_another_school_cannot_turn_it_down(self):
        _url, _report, payment = self.reported()
        outsider = User.objects.create_user(
            "far.bursar", password="pw", role=Role.BURSAR, school=self.elsewhere,
            branch=Branch.all_objects.create(school=self.elsewhere, name="Far"),
        )
        staff = Client()
        staff.force_login(outsider)
        response = staff.post(reverse("payments:not_in_bank", args=[payment.pk]), {"reason": "x"})
        self.assertEqual(response.status_code, 404)
        payment.refresh_from_db()
        self.assertEqual(payment.status, PaymentStatus.PENDING)



class PayScreenOrderTests(ParentAppTestCase):
    def test_the_screen_reads_in_the_order_a_parent_acts(self):
        self.enter(self.ejiro)
        html = self.client.get(reverse("parents:pay")).content.decode()
        order = ["Ejiro Okafor", "+ Pay for another child", "Transfer to the school's account",
                 "1234567890", "How much are you paying?", "Your name", "Your phone number",
                 "Add a screenshot", "I've made the transfer"]
        found = [html.find(text) for text in order]
        self.assertNotIn(-1, found, dict(zip(order, found)))
        self.assertEqual(found, sorted(found))
        self.assertIn('class="sc-sticky-cta"', html)
        self.assertEqual(html.count("data-copy="), 2)


class UnreachableNumbersTests(ParentAppTestCase):
    """The staff card and list of children no parent can find by phone."""

    def setUp(self):
        # Tunde has no usable number: a landline. Chioma's first is a typo but
        # her second number works, so she can still be found.
        Student.all_objects.filter(pk=self.other.pk).update(parent_phone="01 234 5678", parent_phone_alt="")
        Student.all_objects.filter(pk=self.chioma.pk).update(
            parent_phone="0803111", parent_phone_alt="08031112345",
        )

    def test_the_parent_app_page_counts_them_and_links_to_the_list(self):
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("parent_app:index"))
        self.assertEqual(response.context["unreachable_count"], 1)
        self.assertContains(response, "1 child can't be found by phone")
        self.assertContains(response, reverse("parent_app:phones"))

    def test_the_list_shows_only_those_with_no_usable_number(self):
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("parent_app:phones"))
        self.assertEqual(response.context["unreachable"], [self.other])
        self.assertContains(response, 'name="action" value="fix"')

    def test_the_bursar_fixes_a_number_and_it_is_logged(self):
        self.client.force_login(self.bursar)
        response = self.client.post(reverse("parent_app:phones"), {
            "action": "fix", "student": self.other.pk, "phone": "+234 809 999 0000",
        })
        self.assertRedirects(response, reverse("parent_app:phones"))
        self.other.refresh_from_db()
        self.assertEqual(self.other.parent_phone, "08099990000")
        event = AuditEvent.all_objects.get(action="student.parent_phone_changed")
        self.assertEqual(event.target_id, str(self.other.pk))
        self.assertEqual(event.actor, self.bursar)
        # Now findable by phone.
        self.assertEqual(services.find_by_phone(self.school, phone="08099990000", first_name="Tunde"), [self.other])

    def test_a_number_that_is_not_a_mobile_is_refused(self):
        self.client.force_login(self.bursar)
        response = self.client.post(reverse("parent_app:phones"), {
            "action": "fix", "student": self.other.pk, "phone": "12345",
        })
        self.assertContains(response, "Enter a mobile like", status_code=400)
        self.other.refresh_from_db()
        self.assertEqual(self.other.parent_phone, "01 234 5678")

    def test_another_schools_child_cannot_be_changed(self):
        self.client.force_login(self.bursar)
        response = self.client.post(reverse("parent_app:phones"), {
            "action": "fix", "student": self.stranger.pk, "phone": "08099990000",
        })
        self.assertEqual(response.status_code, 403)

    def test_it_needs_the_parent_app(self):
        SchoolModule.all_objects.filter(school=self.school).update(enabled=False)
        self.client.force_login(self.bursar)
        self.assertEqual(self.client.get(reverse("parent_app:phones")).status_code, 403)


@override_settings(RATE_LIMITS_ENABLED=True)
class AskNumberTests(ParentAppTestCase):
    """A parent whose number found no child asks the school to add it."""

    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def url(self):
        return reverse("parents:ask_number", args=[self.school.slug])

    def ask(self, name="Tunde Bello", klass=None, phone="0812 345 6789", ip="10.0.0.1"):
        return self.client.post(self.url(), {
            "child_name": name, "school_class": (klass or self.p4).pk, "phone": phone,
        }, REMOTE_ADDR=ip)

    def test_a_failed_look_up_offers_it_and_fills_it_in(self):
        response = self.client.post(reverse("parents:school", args=[self.school.slug]), {
            "how": "phone", "phone": "0812 345 6789", "first_name": "Tunde",
        })
        self.assertContains(response, "Ask the school to add my number", status_code=404)
        form = self.client.get(self.url())
        self.assertContains(form, 'value="Tunde"')
        self.assertContains(form, 'value="0812 345 6789"')
        self.assertContains(form, "Primary 4")
        # Never a list of children.
        self.assertNotContains(form, "Okafor")

    def test_sending_it_tells_the_bursar_and_makes_a_task(self):
        response = self.ask()
        self.assertContains(response, "Sent to the school")
        request = NumberRequest.all_objects.get()
        self.assertEqual(
            (request.child_name, request.phone, request.branch, request.school_class),
            ("Tunde Bello", "08123456789", self.branch, self.p4),
        )
        notice = Notification.objects.get(recipient=self.bursar, kind="parent_number")
        self.assertEqual(notice.title, "A parent asked to be added for Tunde Bello")
        self.assertEqual(notice.url, reverse("parent_app:phones"))
        self.client.force_login(self.bursar)
        home = self.client.get(reverse("core:bursar_dashboard"))
        self.assertContains(home, "1 parent asking to be added")

    def test_the_same_request_twice_is_one_task(self):
        self.ask()
        self.ask(name="tunde  bello")
        self.assertEqual(NumberRequest.all_objects.count(), 1)

    def test_one_tap_saves_it_as_the_second_number(self):
        self.ask()
        request = NumberRequest.all_objects.get()
        self.client.force_login(self.bursar)
        page = self.client.get(reverse("parent_app:phones"))
        self.assertEqual(page.context["asking"][0]["candidates"], [self.other])
        self.assertContains(page, "Save to Tunde Bello")
        self.client.post(reverse("parent_app:phones"), {
            "action": "save", "request": request.pk, "student": self.other.pk,
        })
        self.other.refresh_from_db()
        self.assertEqual(self.other.parent_phone, "08031112345")  # kept
        self.assertEqual(self.other.parent_phone_alt, "08123456789")
        request.refresh_from_db()
        self.assertEqual(request.status, NumberRequestStatus.SAVED)
        self.assertEqual(request.handled_by, self.bursar)
        # The parent can now find Tunde with that number.
        self.client.logout()
        found = self.client.post(reverse("parents:school", args=[self.school.slug]), {
            "how": "phone", "phone": "08123456789", "first_name": "Tunde",
        })
        self.assertRedirects(found, reverse("parents:pay"))

    def test_dismissing_takes_it_off_the_list(self):
        self.ask()
        request = NumberRequest.all_objects.get()
        self.client.force_login(self.bursar)
        self.client.post(reverse("parent_app:phones"), {"action": "dismiss", "request": request.pk})
        request.refresh_from_db()
        self.assertEqual(request.status, NumberRequestStatus.DISMISSED)
        self.assertEqual(self.client.get(reverse("parent_app:phones")).context["asking"], [])

    def test_a_class_from_another_school_and_a_bad_number_are_refused(self):
        other_class = Class.all_objects.exclude(branch__school=self.school).first()
        self.assertContains(self.ask(klass=other_class), "Pick your child&#x27;s class.", status_code=400)
        self.assertContains(self.ask(phone="123"), "Enter a phone number like", status_code=400)
        self.assertFalse(NumberRequest.all_objects.exists())

    def test_it_is_rate_limited_per_number(self):
        for name in ("A One", "B Two", "C Three"):
            self.assertEqual(self.ask(name=name).status_code, 200)
        self.assertContains(self.ask(name="D Four", ip="10.9.9.9"), "Too many requests", status_code=429)
