"""Step 5 of sign-up: each class's school fees on one screen (apps/core/welcome_fees.py)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.academics.models import Class, Level
from apps.core.roles import Role
from apps.fees.models import FeeComponent, FeeStructure, Term, TermSequence
from apps.schools.models import Branch, School

from .tests_auth import signup_post
from .welcome_fees import guess_session

User = get_user_model()


class GuessSessionTests(TestCase):
    def test_the_school_year_runs_september_to_july(self):
        self.assertEqual(guess_session(date(2026, 12, 19)), ("2026/2027", TermSequence.FIRST))
        self.assertEqual(guess_session(date(2027, 2, 1)), ("2026/2027", TermSequence.SECOND))
        self.assertEqual(guess_session(date(2027, 5, 1)), ("2026/2027", TermSequence.THIRD))


class WelcomeFeesTests(TestCase):
    url = reverse("core:welcome_fees")

    @classmethod
    def setUpTestData(cls):
        cls.school = School.all_objects.create(name="Bright Future Academy")
        cls.branch = Branch.all_objects.create(school=cls.school, name="Main")
        cls.p1 = Class.all_objects.create(
            branch=cls.branch, name="Primary 1", level=Level.PRIMARY, year_in_level=1,
        )
        cls.p2 = Class.all_objects.create(
            branch=cls.branch, name="Primary 2", level=Level.PRIMARY, year_in_level=2,
        )
        cls.owner = User.objects.create_user(
            "owner", password="pw", role=Role.SCHOOL_OWNER, school=cls.school
        )

    def setUp(self):
        self.client.force_login(self.owner)

    def welcome_get(self):
        return self.client.get(self.url, {"welcome": "1", "next": "/founding/go-live/"})

    def test_the_step_lists_every_class_with_the_stepper_and_skip(self):
        response = self.welcome_get()
        self.assertContains(response, "Step 5 of 5")
        self.assertContains(response, "Primary 1")
        self.assertContains(response, "Primary 2")
        self.assertContains(response, 'href="/founding/go-live/"')
        self.assertContains(response, "Which term are you in now?")

    def test_saving_makes_the_term_and_a_school_fees_line_per_class(self):
        response = self.client.post(self.url, {
            "welcome": "1", "next": "/founding/go-live/",
            "session": "2026/2027", "sequence": "1",
            f"class_{self.p1.pk}": "45,000", f"class_{self.p2.pk}": "",
        })
        self.assertRedirects(response, "/founding/go-live/", fetch_redirect_response=False)
        term = Term.all_objects.get(branch=self.branch)
        self.assertTrue(term.is_current)
        self.assertEqual(term.name, "First Term 2026/2027")
        line = FeeComponent.all_objects.get(fee_structure__school_class=self.p1)
        self.assertEqual((line.name, line.amount), ("School fees", Decimal("45000")))
        # A blank box is left for later.
        self.assertFalse(FeeStructure.all_objects.filter(school_class=self.p2).exists())

    def test_saving_again_changes_the_amount_and_keeps_the_term(self):
        data = {"session": "2026/2027", "sequence": "1", f"class_{self.p1.pk}": "45000"}
        self.client.post(self.url, data)
        self.client.post(self.url, {f"class_{self.p1.pk}": "50,000"})
        self.assertEqual(Term.all_objects.filter(branch=self.branch).count(), 1)
        line = FeeComponent.all_objects.get(fee_structure__school_class=self.p1)
        self.assertEqual(line.amount, Decimal("50000"))

    def test_a_class_priced_line_by_line_is_shown_not_flattened(self):
        term = Term.all_objects.create(
            branch=self.branch, name="First Term 2026/2027", academic_year="2026/2027",
            sequence=1, is_current=True,
        )
        structure = FeeStructure.all_objects.create(school_class=self.p1, term=term)
        FeeComponent.all_objects.create(fee_structure=structure, name="Tuition", amount=30000)
        FeeComponent.all_objects.create(fee_structure=structure, name="Books", amount=8000)

        page = self.client.get(self.url)
        self.assertContains(page, "Set on Fee structures")
        self.assertNotContains(page, "Which term are you in now?")
        self.client.post(self.url, {f"class_{self.p1.pk}": "99000"})
        self.assertEqual(structure.total, Decimal("38000"))

    def test_a_wrong_amount_is_shown_and_nothing_is_saved(self):
        response = self.client.post(self.url, {
            "session": "2026/2027", "sequence": "1", f"class_{self.p1.pk}": "lots",
        })
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "Type an amount like 50,000.", status_code=400)
        self.assertFalse(Term.all_objects.exists())

    def test_another_schools_class_cannot_be_priced(self):
        other = School.all_objects.create(name="Elsewhere")
        klass = Class.all_objects.create(
            branch=Branch.all_objects.create(school=other, name="Main"),
            name="Primary 1", level=Level.PRIMARY, year_in_level=1,
        )
        self.client.post(self.url, {
            "session": "2026/2027", "sequence": "1", f"class_{klass.pk}": "45000",
        })
        self.assertFalse(FeeStructure.all_objects.filter(school_class=klass).exists())

    def test_a_bursar_without_manage_fees_is_refused_or_allowed_by_capability(self):
        from apps.core.permissions import Capability, has_capability

        bursar = User.objects.create_user(
            "bursar", password="pw", role=Role.BURSAR, school=self.school, branch=self.branch,
        )
        self.client.force_login(bursar)
        expected = 200 if has_capability(bursar, Capability.MANAGE_FEES) else 403
        self.assertEqual(self.client.get(self.url).status_code, expected)


class SignupGoesThroughFeesTests(TestCase):
    def test_after_where_parents_pay_comes_the_fees_step_then_go_live(self):
        response = self.client.post(reverse("core:signup"), signup_post())
        bank = response["Location"]
        self.assertIn(reverse("core:payment_account"), bank)
        page = self.client.get(bank)
        skip = page.context["next_url"]
        self.assertTrue(skip.startswith(reverse("core:welcome_fees")))
        fees = self.client.get(skip)
        self.assertContains(fees, "Step 5 of 5")
        self.assertEqual(fees.context["next_url"], reverse("founding:go_live"))
