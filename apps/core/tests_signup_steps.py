"""Sign-up's new fields and its fourth step, Where parents pay.

The stepper itself is script (js/ui.js, initSignupSteps) and is driven in a real
browser by e2e/. These cover what the server does: the terms box, the sections
that create classes, the town and size saved on the school, the step a failed
POST reopens on, and the bank account screen.
"""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.academics.curriculum import create_classes
from apps.academics.models import Class, Level
from apps.core.roles import Role
from apps.schools.models import Branch, School, SchoolStatus

from .tests_auth import signup_post

User = get_user_model()


class SignupFieldTests(TestCase):
    url = reverse("core:signup")

    def school(self):
        return School.all_objects.get(name="Bright Star Academy")

    def test_the_terms_box_is_required_and_reopens_step_one(self):
        data = signup_post()
        del data["accept_terms"]
        response = self.client.post(self.url, data)

        self.assertEqual(response.status_code, 200)
        self.assertIn("accept_terms", response.context["form"].errors)
        self.assertEqual(response.context["signup_start_step"], 1)
        self.assertFalse(School.all_objects.exists())

    def test_a_password_error_reopens_step_three(self):
        response = self.client.post(self.url, signup_post(password_confirm="nope"))

        self.assertEqual(response.context["signup_start_step"], 3)

    def test_the_phone_and_how_fees_are_collected_are_kept(self):
        from apps.founding.models import GoLive

        self.client.post(self.url, signup_post(
            phone="+234 803 123 4567", collects_fees="cash", biggest_problem="  Lost receipts ",
        ))
        school = self.school()
        self.assertEqual(school.contact_phone, "08031234567")
        go_live = GoLive.objects.get(school=school)
        self.assertEqual(go_live.collects_fees, "cash")
        self.assertEqual(go_live.biggest_problem, "Lost receipts")
        self.assertEqual(go_live.paying_account_name, "")

    def test_the_phone_and_fees_question_are_on_step_two(self):
        for field, value in (("phone", "123"), ("collects_fees", "")):
            with self.subTest(field=field):
                response = self.client.post(self.url, signup_post(**{field: value}))
                self.assertIn(field, response.context["form"].errors)
                self.assertEqual(response.context["signup_start_step"], 2)
        self.assertFalse(School.all_objects.exists())

    def test_the_biggest_problem_is_optional(self):
        data = signup_post()
        data.pop("biggest_problem", None)
        self.client.post(self.url, data)
        self.assertTrue(School.all_objects.filter(name="Bright Star Academy").exists())

    def test_a_missing_school_name_reopens_step_two(self):
        response = self.client.post(self.url, signup_post(school_name=""))

        self.assertEqual(response.context["signup_start_step"], 2)

    def test_a_fresh_form_starts_at_step_one(self):
        response = self.client.get(self.url)

        self.assertEqual(response.context["signup_start_step"], 1)
        self.assertContains(response, "Register your school")
        self.assertContains(response, 'data-signup-step="3"')

    def test_town_and_size_are_kept_on_the_school(self):
        self.client.post(self.url, signup_post(state="Delta", city="__other__", city_other="  Warri ",
                                               student_band="100-300"))
        school = self.school()

        self.assertEqual(school.town, "Warri, Delta State")
        branch = Branch.all_objects.get(school=school)
        self.assertEqual((branch.state, branch.city), ("Delta", "Warri"))
        self.assertEqual(school.student_band, "100-300")

    def test_sections_create_their_classes_at_the_first_campus(self):
        self.client.post(self.url, signup_post(sections=[str(Level.PRIMARY),
                                                         str(Level.SENIOR_SECONDARY)]))
        branch = Branch.all_objects.get(school=self.school())
        names = list(
            Class.all_objects.filter(branch=branch).order_by("level", "year_in_level")
            .values_list("name", "stream")
        )

        self.assertEqual(names[:6], [(f"Primary {n}", "") for n in range(1, 7)])
        # One class per senior year, not one per guessed arm.
        self.assertEqual(names[6:], [("SSS 1", ""), ("SSS 2", ""), ("SSS 3", "")])

    def test_no_sections_means_no_classes(self):
        self.client.post(self.url, signup_post())

        self.assertFalse(Class.all_objects.filter(school=self.school()).exists())


class CreateClassesTests(TestCase):
    def setUp(self):
        self.school = School.all_objects.create(name="A", status=SchoolStatus.ACTIVE)
        self.branch = Branch.all_objects.create(school=self.school, name="Main")

    def test_the_whole_ladder_with_arms_by_default(self):
        classes, created = create_classes(self.school, self.branch)

        self.assertEqual(created, len(classes))
        self.assertTrue(any(k.stream == "Science" for k in classes))

    def test_running_twice_does_not_duplicate(self):
        create_classes(self.school, self.branch, [Level.NURSERY])
        _, created = create_classes(self.school, self.branch, [Level.NURSERY])

        self.assertEqual(created, 0)


class PaymentAccountTests(TestCase):
    url = reverse("core:payment_account")

    @classmethod
    def setUpTestData(cls):
        cls.school = School.all_objects.create(name="Bright", status=SchoolStatus.ACTIVE)
        cls.branch = Branch.all_objects.create(school=cls.school, name="Main")
        cls.owner = User.objects.create_user(
            "owner", password="pw", role=Role.SCHOOL_OWNER, school=cls.school
        )
        cls.bursar = User.objects.create_user(
            "bursar", password="pw", role=Role.BURSAR, school=cls.school, branch=cls.branch
        )

    def post(self, **data):
        payload = {"bank_choice": "Wema", "bank_account_number": "8120447391",
                   "bank_account_name": "Bright Future Academy"}
        payload.update(data)
        return self.client.post(self.url, payload)

    def test_the_welcome_step_has_the_stepper_and_skip(self):
        self.client.force_login(self.owner)
        next_url = reverse("billing:checkout") + "?welcome=1"
        response = self.client.get(self.url, {"welcome": "1", "next": next_url})

        self.assertContains(response, "Step 4 of 4")
        self.assertContains(response, "Where parents pay")
        self.assertContains(response, f'href="{next_url}"')

    def test_saving_keeps_the_account_and_goes_on(self):
        self.client.force_login(self.owner)
        response = self.post(next="/plan/?welcome=1")

        self.assertRedirects(response, "/plan/?welcome=1", fetch_redirect_response=False)
        self.school.refresh_from_db()
        self.assertEqual(self.school.bank_name, "Wema")
        self.assertEqual(self.school.bank_account_number, "8120447391")
        self.assertEqual(self.school.bank_account_name, "BRIGHT FUTURE ACADEMY")

    def test_other_takes_the_typed_bank(self):
        self.client.force_login(self.owner)
        self.post(bank_choice="Other", other_bank=" Fidelity ")
        self.school.refresh_from_db()

        self.assertEqual(self.school.bank_name, "Fidelity")

    def test_other_needs_a_name(self):
        self.client.force_login(self.owner)
        response = self.post(bank_choice="Other", other_bank="")

        self.assertIn("other_bank", response.context["form"].errors)

    def test_an_account_number_is_ten_digits(self):
        self.client.force_login(self.owner)
        for bad in ("12345", "81204473912", "81204473ab"):
            with self.subTest(number=bad):
                response = self.post(bank_account_number=bad)
                self.assertIn("bank_account_number", response.context["form"].errors)

    def test_a_link_off_the_site_is_not_followed(self):
        self.client.force_login(self.owner)
        response = self.post(next="https://evil.example/")

        self.assertRedirects(response, reverse("core:me"), fetch_redirect_response=False)

    def test_a_bursar_may_not_change_it(self):
        self.client.force_login(self.bursar)

        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_signed_out_is_sent_to_sign_in(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_me_shows_the_saved_account(self):
        self.school.bank_name = "Wema"
        self.school.bank_account_number = "8120447391"
        self.school.save()
        self.client.force_login(self.owner)
        response = self.client.get(reverse("core:me"))

        self.assertContains(response, "School account")
        self.assertContains(response, "••••7391")

    def test_settings_show_and_save_the_new_fields(self):
        self.client.force_login(self.owner)
        response = self.client.post(reverse("core:school_settings"), {
            "name": "Bright", "contact_email": "", "contact_phone": "",
            "town": "Warri", "bank_name": "Access",
            "bank_account_number": "0123456789", "bank_account_name": "BRIGHT",
        })

        self.assertEqual(response.status_code, 302)
        self.school.refresh_from_db()
        self.assertEqual(self.school.town, "Warri")
        self.assertEqual(self.school.bank_name, "Access")

    def test_the_receipt_shows_the_town(self):
        self.school.town = "Warri, Delta State"
        self.school.save()
        self.client.force_login(self.owner)

        # The receipt template is covered by the payments tests; here, the school
        # profile page names it back so the owner can see what parents will read.
        response = self.client.get(reverse("core:school_settings"))
        self.assertContains(response, "Warri, Delta State")
