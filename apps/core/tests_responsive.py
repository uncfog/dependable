"""The parts of the phone experience the server is responsible for.

How pages actually lay out is checked in a real browser, in e2e/. This covers what
it sends: which shortcuts each role gets, the student search behind the payment
form, the error pages, and that nothing depends on a third party's fonts.
"""

from __future__ import annotations

from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from apps.academics.models import Class, Level
from apps.core.navigation import bottom_nav_for, nav_for
from apps.core.roles import Role
from apps.fees.models import Term, TermSequence
from apps.schools.models import Branch, School, SchoolStatus
from apps.students.models import Sex, Student, StudentStatus

User = get_user_model()


class ResponsiveTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.school = School.all_objects.create(name="Alpha", status=SchoolStatus.ACTIVE)
        cls.north = Branch.all_objects.create(school=cls.school, name="North")
        cls.south = Branch.all_objects.create(school=cls.school, name="South")
        cls.klass = Class.all_objects.create(
            branch=cls.north, name="JSS 1", level=Level.JUNIOR_SECONDARY, year_in_level=1
        )
        cls.south_class = Class.all_objects.create(
            branch=cls.south, name="JSS 1", level=Level.JUNIOR_SECONDARY, year_in_level=1
        )
        for branch in (cls.north, cls.south):
            Term.all_objects.create(
                branch=branch, name="First", academic_year="2026/2027",
                sequence=TermSequence.FIRST, is_current=True,
            )
        cls.ada = cls.student("N/1", "Ada", "Obi")
        cls.bola = cls.student("N/2", "Bola", "Ade")
        cls.gone = cls.student("N/3", "Gone", "Obi", status=StudentStatus.WITHDRAWN)
        cls.south_kid = cls.student("S/1", "Sade", "Obi", klass=cls.south_class)
        cls.owner = User.objects.create_user(
            "owner", password="pw", role=Role.SCHOOL_OWNER, school=cls.school
        )
        cls.principal = User.objects.create_user(
            "principal", password="pw", role=Role.PRINCIPAL, school=cls.school, branch=cls.north
        )
        cls.bursar = User.objects.create_user(
            "bursar", password="pw", role=Role.BURSAR, school=cls.school, branch=cls.north
        )
        cls.platform = User.objects.create_user(
            "platform", password="pw", role=Role.PLATFORM_OWNER
        )

    @classmethod
    def student(cls, number, first, last, klass=None, **extra):
        klass = klass or cls.klass
        return Student.all_objects.create(
            branch=klass.branch, school_class=klass, admission_number=number,
            first_name=first, last_name=last, sex=Sex.FEMALE, parent_name="P",
            parent_phone="08031234567", **extra,
        )


class BottomNavTests(ResponsiveTestCase):
    def labels(self, role, capabilities=frozenset(), modules=frozenset()):
        sections = nav_for(role, "", capabilities, modules)
        return [item.label for item in bottom_nav_for(role, sections)]

    def test_each_role_gets_the_screens_it_lives_on(self):
        # Results has Reports' old place; Reports is on Me.
        for role in (Role.SCHOOL_OWNER, Role.PRINCIPAL):
            with self.subTest(role=role):
                self.assertEqual(
                    self.labels(role, {"view_results"}, {"results"}),
                    ["Home", "Students", "Fees", "Results", "Me"],
                )
        # A bursar has no Results, so keeps Reports there.
        self.assertEqual(
            self.labels(Role.BURSAR, {"view_results"}, {"results"}),
            ["Home", "Students", "Fees", "Reports", "Me"],
        )

    def test_a_school_with_results_off_keeps_reports_in_the_bar(self):
        for role in (Role.SCHOOL_OWNER, Role.PRINCIPAL):
            with self.subTest(role=role):
                self.assertEqual(
                    self.labels(role), ["Home", "Students", "Fees", "Reports", "Me"]
                )

    def test_a_platform_account_gets_its_own_screens(self):
        labels = self.labels(Role.PLATFORM_OWNER, capabilities={"view_staff"})

        self.assertEqual(labels, ["Home", "Schools", "Users", "Students", "Me"])

    def test_it_never_offers_what_the_sidebar_does_not(self):
        """A shortcut has to pass the same gates, or it is a door that slams.

        Me is the one exception: every signed-in account has its own page. Fees
        (Fees by class) rides on the Reports entry, as the report's own view."""
        me = reverse("core:me")
        fees, report = reverse("reports:by_class"), reverse("reports:index")
        for role in Role.values:
            sections = nav_for(role, "", frozenset(), frozenset())
            hrefs = {item.href for section in sections for item in section.items}
            for item in bottom_nav_for(role, sections):
                if item.href == fees:
                    self.assertIn(report, hrefs)
                elif item.href != me:
                    self.assertIn(item.href, hrefs)

    def test_fees_opens_fees_by_class_and_lights_alone(self):
        sections = nav_for(Role.SCHOOL_OWNER, "/reports/classes/", frozenset(), frozenset())
        bar = {item.label: item for item in bottom_nav_for(
            Role.SCHOOL_OWNER, sections, "/reports/classes/")}
        self.assertEqual(bar["Fees"].href, reverse("reports:by_class"))
        self.assertTrue(bar["Fees"].active)
        self.assertFalse(bar["Reports"].active)

    def test_no_role_no_bar(self):
        self.assertEqual(bottom_nav_for(None, []), [])

    def test_it_is_on_the_page_with_the_way_to_everything_else(self):
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("core:bursar_dashboard"))

        self.assertContains(response, 'class="bottom-nav')
        # No side menu on a phone: Me leads to the Menu.
        self.assertNotContains(response, 'id="mobile-nav')
        self.assertContains(response, f'href="{reverse("core:me")}"')

    def test_the_current_screen_is_marked(self):
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("students:student_list"))

        active = [i.label for i in response.context["bottom_nav"] if i.active]
        self.assertEqual(active, ["Students"])

    def test_me_is_marked_on_me_and_all_services(self):
        self.client.force_login(self.bursar)
        for name in ("core:me", "core:services"):
            with self.subTest(page=name):
                response = self.client.get(reverse(name))
                active = [i.label for i in response.context["bottom_nav"] if i.active]
                self.assertEqual(active, ["Me"])

    def test_fee_structures_are_reached_from_me(self):
        # Me has one "Session, terms & fees" row; fees are set from the terms.
        self.client.force_login(self.owner)
        response = self.client.get(reverse("core:me"))
        self.assertContains(response, f'href="{reverse("fees:term_list")}"')
        self.assertContains(response, "Session, terms &amp; fees")
        # A bursar has no Terms page, so Me gives them the fees directly.
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("core:me"))
        self.assertContains(response, f'href="{reverse("fees:structure_list")}"')

    def test_results_in_the_bar_and_reports_on_me(self):
        results, reports = reverse("results:index"), reverse("reports:index")
        for user in (self.owner, self.principal):
            with self.subTest(role=user.role):
                self.client.force_login(user)
                response = self.client.get(reverse("core:me"))
                bar = response.content.decode().split('class="bottom-nav', 1)[1]
                self.assertIn(f'href="{results}"', bar)
                self.assertContains(response, "Briefing, collections and downloads")
                self.assertContains(response, f'href="{reports}"')
                # Results is in the bar, so Me does not repeat it.
                self.assertNotContains(response, "Marks, report cards and publishing")
        # A bursar keeps Reports in the bar, so Me does not repeat it.
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("core:me"))
        self.assertNotContains(response, "Briefing, collections and downloads")
        self.assertNotContains(response, f'href="{results}"')

    def test_signed_out_pages_do_not_have_it(self):
        self.assertNotContains(self.client.get(reverse("login")), 'class="bottom-nav')


class StudentSearchTests(ResponsiveTestCase):
    url = reverse("payments:student_search")

    def search(self, user, q):
        self.client.force_login(user)
        return self.client.get(self.url, {"q": q})

    def results(self, user, q):
        return self.search(user, q).json()["results"]

    def test_finds_by_name_or_number(self):
        self.assertTrue(any("Ada Obi" in r for r in self.results(self.bursar, "ada")))
        self.assertTrue(any("Ada Obi" in r for r in self.results(self.bursar, "N/1")))

    def test_every_word_has_to_match(self):
        results = self.results(self.bursar, "obi ada")

        self.assertEqual(len(results), 1)
        self.assertIn("Ada Obi", results[0])

    def test_only_children_who_are_here(self):
        self.assertFalse(any("Gone" in r for r in self.results(self.bursar, "obi")))

    def test_another_campus_is_not_searched(self):
        self.assertFalse(any("Sade" in r for r in self.results(self.bursar, "obi")))
        self.assertTrue(any("Sade" in r for r in self.results(self.owner, "obi")))

    def test_another_school_is_not_searched(self):
        other = School.all_objects.create(name="Bravo", status=SchoolStatus.ACTIVE)
        stranger = User.objects.create_user(
            "stranger", password="pw", role=Role.SCHOOL_OWNER, school=other
        )

        self.assertEqual(self.results(stranger, "obi"), [])

    def test_a_shared_number_comes_back_naming_the_campus(self):
        self.student("N/1", "Twin", "Eze", klass=self.south_class)

        results = self.results(self.owner, "N/1")

        self.assertEqual(len(results), 2)
        self.assertTrue(all("North" in r or "South" in r for r in results))

    def test_a_result_is_accepted_by_the_form_as_that_child(self):
        self.student("N/1", "Twin", "Eze", klass=self.south_class)
        chosen = next(r for r in self.results(self.owner, "N/1") if "Twin" in r)

        # The picker is the correction form's (Pending receipts, Edit payment).
        from apps.core.tenancy import scope_to
        from apps.payments.forms import PaymentForm

        with scope_to(school_id=self.owner.school_id, branch_id=None, role=Role.SCHOOL_OWNER):
            form = PaymentForm(data={
                "student": chosen, "amount": "100", "date_paid": "05/01/2026",
                "label": "school_fees", "method": "cash", "confirm_now": "on",
            })
            self.assertTrue(form.is_valid(), form.errors)
            self.assertEqual(form.cleaned_data["student"].first_name, "Twin")

    def test_too_short_a_search_returns_nothing(self):
        self.assertEqual(self.results(self.bursar, "a"), [])

    def test_a_large_roster_is_capped(self):
        for number in range(30):
            self.student(f"X/{number}", "Same", "Name")

        self.assertLessEqual(len(self.results(self.bursar, "same")), 20)

    def test_signed_out_gets_nothing(self):
        self.assertEqual(self.client.get(self.url, {"q": "ada"}).status_code, 302)

    def test_it_needs_the_right_to_record_payments(self):
        with mock.patch("apps.core.permissions.capabilities_for", return_value=frozenset()):
            self.assertEqual(self.search(self.bursar, "ada").status_code, 403)

    def test_the_form_no_longer_ships_the_whole_roster(self):
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("payments:record"))

        self.assertNotContains(response, "Ada Obi")
        self.assertContains(
            response, 'data-search-url="%s"' % reverse("payments:record_search")
        )


class ErrorPageTests(ResponsiveTestCase):
    def test_a_missing_page_is_ours(self):
        response = self.client.get("/no-such-page/")

        self.assertEqual(response.status_code, 404)
        self.assertContains(response, "SchoolCord", status_code=404)
        self.assertContains(response, "name=\"viewport\"", status_code=404)

    def test_a_crash_is_ours_and_needs_no_database(self):
        client = Client(raise_request_exception=False)
        with mock.patch(
            "apps.core.views.LandingView.get", side_effect=RuntimeError("boom")
        ):
            response = client.get(reverse("core:landing"))

        self.assertEqual(response.status_code, 500)
        self.assertContains(response, "SchoolCord", status_code=500)
        self.assertNotIn("boom", response.content.decode())

    def test_an_expired_form_explains_itself(self):
        client = Client(enforce_csrf_checks=True)
        response = client.post(reverse("login"), {"username": "x", "password": "y"})

        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "expired", status_code=403)
        self.assertContains(response, "SchoolCord", status_code=403)


class SelfHostedFontTests(ResponsiveTestCase):
    def test_no_page_asks_a_third_party_for_fonts(self):
        templates = Path(settings.BASE_DIR, "templates")
        for path in templates.rglob("*.html"):
            if "email" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("fonts.googleapis.com", text, path.name)
            self.assertNotIn("fonts.gstatic.com", text, path.name)

    def test_every_font_the_stylesheet_names_is_shipped(self):
        import re

        source = Path(settings.BASE_DIR, "static", "css", "tokens.css").read_text(encoding="utf-8")
        names = re.findall(r"\.\./fonts/([\w.-]+\.woff2)", source)

        self.assertGreater(len(names), 5)
        for name in names:
            self.assertTrue(Path(settings.BASE_DIR, "static", "fonts", name).exists(), name)

    def test_the_naira_sign_is_inside_a_range_we_ship(self):
        import re

        source = Path(settings.BASE_DIR, "static", "css", "tokens.css").read_text(encoding="utf-8")
        for family in ("DM Sans", "DM Mono", "Fraunces"):
            ranges = re.findall(
                r'font-family: "%s";.*?unicode-range: ([^;]+);' % family, source, re.S
            )
            self.assertTrue(any("U+20A0-20AB" in r for r in ranges), family)

    def test_every_layout_loads_the_tokens_before_the_stylesheet(self):
        templates = Path(settings.BASE_DIR, "templates")
        for path in templates.rglob("*.html"):
            text = path.read_text(encoding="utf-8")
            if "css/app.css" not in text:
                continue
            self.assertIn("css/tokens.css", text, path.name)
            self.assertLess(text.index("css/tokens.css"), text.index("css/app.css"), path.name)
