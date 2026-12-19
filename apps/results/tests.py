"""Results: the marking rules, the staff screens, the school's own settings, and the
parent app's view of a published result, held for fees where the school says so."""

from __future__ import annotations

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from apps.academics.models import Class, Level, Subject
from apps.core import modules
from apps.core.navigation import nav_for
from apps.core.permissions import Capability, capabilities_for
from apps.core.roles import Role
from apps.fees.models import FeeComponent, FeeStructure, Term, TermSequence
from apps.parents import services as parent_services
from apps.payments.models import Payment, PaymentStatus
from apps.schools.models import Branch, School, SchoolModule, SchoolStatus
from apps.students.models import Sex, Student

from . import cards
from .forms import parse_bands, parse_columns, parse_mark
from .models import ClassResult, ResultStatus, Score, ScoreGroup, StudentReport

User = get_user_model()


class ParsingTests(SimpleTestCase):
    def test_columns_read_the_way_schools_write_them(self):
        self.assertEqual(
            parse_columns("1st Test 20, 2nd Test: 20\nExam (60)"),
            [{"label": "1st Test", "max": 20}, {"label": "2nd Test", "max": 20},
             {"label": "Exam", "max": 60}],
        )

    def test_a_column_needs_a_mark(self):
        with self.assertRaises(ValidationError):
            parse_columns("Exam")

    def test_bands_must_reach_zero_and_not_repeat(self):
        self.assertEqual(parse_bands(["50", "0"], ["Pass", "Fail"], ["", ""])[0], (50, "Pass", ""))
        with self.assertRaises(ValidationError):
            parse_bands(["50"], ["Pass"], [""])
        with self.assertRaises(ValidationError):
            parse_bands(["50", "50", "0"], ["A", "B", "C"], ["", "", ""])

    def test_marks(self):
        self.assertIsNone(parse_mark("", 20))
        self.assertEqual(parse_mark("7.5", 10), Decimal("7.5"))
        for bad in ("21", "-1", "x", "7.3"):
            with self.assertRaises(ValidationError):
                parse_mark(bad, 20)

    def test_numbers_print_plainly(self):
        # Decimal("540").normalize() is "5.4E+2"; a report card must say 540.
        self.assertEqual(cards.show_number(Decimal("540.00")), "540")
        self.assertEqual(cards.show_number(Decimal("72.50")), "72.5")

    def test_ordinals(self):
        self.assertEqual([cards.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22)],
                         ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd"])


class ResultsTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.school = School.all_objects.create(
            name="Eris", status=SchoolStatus.ACTIVE, bank_verified_at=timezone.now(),
            bank_name="GTBank", bank_account_number="0123456789", bank_account_name="Eris",
        )
        cls.branch = Branch.all_objects.create(school=cls.school, name="Main")
        cls.klass = Class.all_objects.create(
            branch=cls.branch, name="Primary 1", level=Level.PRIMARY, year_in_level=1,
        )
        cls.term = Term.all_objects.create(
            branch=cls.branch, name="First Term 2026/2027", academic_year="2026/2027",
            sequence=TermSequence.FIRST, is_current=True,
        )
        cls.english = Subject.all_objects.create(branch=cls.branch, name="English")
        cls.maths = Subject.all_objects.create(branch=cls.branch, name="Maths")
        cls.phonics = Subject.all_objects.create(branch=cls.branch, name="Phonics")
        for subject in (cls.english, cls.maths, cls.phonics):
            subject.classes.add(cls.klass)
        structure = FeeStructure.all_objects.create(school_class=cls.klass, term=cls.term)
        FeeComponent.all_objects.create(fee_structure=structure, name="Tuition", amount=Decimal("50000"))

        cls.owner = User.objects.create_user("owner", password="pw", role=Role.SCHOOL_OWNER, school=cls.school)
        cls.principal = User.objects.create_user(
            "principal", password="pw", role=Role.PRINCIPAL, school=cls.school, branch=cls.branch)
        cls.bursar = User.objects.create_user(
            "bursar", password="pw", role=Role.BURSAR, school=cls.school, branch=cls.branch)

        other = School.all_objects.create(name="Other", status=SchoolStatus.ACTIVE)
        other_branch = Branch.all_objects.create(school=other, name="X")
        cls.other_class = Class.all_objects.create(
            branch=other_branch, name="Primary 1", level=Level.PRIMARY, year_in_level=1)
        cls.other_term = Term.all_objects.create(
            branch=other_branch, name="First Term", academic_year="2026/2027",
            sequence=TermSequence.FIRST, is_current=True)

    def setUp(self):
        self.ada = self.student("A/1", "Ada", "Obi")
        self.bola = self.student("A/2", "Bola", "Ade")
        self.chidi = self.student("A/3", "Chidi", "Eze")

    def student(self, number, first, last):
        return Student.all_objects.create(
            school_class=self.klass, admission_number=number, first_name=first, last_name=last,
            sex=Sex.FEMALE, parent_name="P", parent_phone="08031234567",
        )

    def mark(self, student, subject, *marks):
        Score.all_objects.update_or_create(
            student=student, term=self.term, subject=subject,
            defaults={"branch": self.branch, "marks": [str(m) if m is not None else None for m in marks]},
        )

    def pay(self, student, amount):
        Payment.all_objects.create(
            branch=self.branch, student=student, term=self.term, amount=Decimal(amount),
            status=PaymentStatus.CONFIRMED,
        )

    def sheet(self):
        return cards.class_cards(self.klass, self.term)


class MarkingTests(ResultsTestCase):
    def test_defaults_are_two_tests_and_an_exam(self):
        sheet = self.sheet()
        group = sheet.marking.default
        self.assertEqual(group.maximum, 100)
        self.assertEqual([b.remark for b in sheet.marking.bands][0], "Excellent")
        self.assertEqual(len(sheet.cards), 3)

    def test_totals_average_remarks_and_shared_positions(self):
        self.mark(self.ada, self.english, 20, 15, 50)     # 85 Excellent
        self.mark(self.ada, self.maths, 15, 15, 40)       # 70 Very good
        self.mark(self.bola, self.english, 18, 20, 40)    # 78
        self.mark(self.bola, self.maths, 15, 15, 47)      # 77 -> 155, same as Ada
        self.mark(self.chidi, self.english, 10, 10, 20)   # 40 Failed
        sheet = self.sheet()
        ada, bola, chidi = (sheet.card_for(s.pk) for s in (self.ada, self.bola, self.chidi))
        self.assertEqual(ada.obtained, Decimal("155"))
        self.assertEqual(ada.possible, 200)
        self.assertEqual(ada.average, Decimal("77.50"))
        self.assertEqual([l.remark for l in ada.lines if l.entered], ["Excellent", "Very good"])
        self.assertEqual((ada.position, bola.position, chidi.position), (1, 1, 3))
        self.assertEqual(chidi.lines[0].remark, "Failed")
        # Phonics has no marks: not a zero, and not counted.
        self.assertFalse(next(l for l in ada.lines if l.subject == self.phonics).entered)

    def test_a_group_out_of_fifty_is_remarked_by_percentage(self):
        settings = cards.settings_for(self.school.pk)
        early = ScoreGroup.all_objects.create(
            school=self.school, name="Early skills", order=1,
            columns=[{"label": "1st Test", "max": 10}, {"label": "2nd Test", "max": 10},
                     {"label": "Exam", "max": 30}],
        )
        early.subjects.add(self.phonics)
        self.mark(self.ada, self.phonics, 7, 7, 20)  # 34 of 50 = 68% Good
        card = self.sheet().card_for(self.ada.pk)
        line = next(l for l in card.lines if l.subject == self.phonics)
        self.assertEqual((line.total, line.maximum, line.remark), (Decimal("34"), 50, "Good"))
        self.assertEqual([t.group.name for t in card.tables], ["Main subjects", "Early skills"])
        self.assertTrue(settings.pk)

    def test_letters_or_both(self):
        settings = cards.settings_for(self.school.pk)
        settings.remark_style = "both"
        settings.save()
        self.mark(self.ada, self.english, 20, 20, 50)
        line = self.sheet().card_for(self.ada.pk).lines[0]
        self.assertEqual(line.remark, "A · Excellent")

    def test_overview_counts_complete_marks(self):
        self.mark(self.ada, self.english, 20, 15, 50)
        self.mark(self.bola, self.english, 20, None, 50)
        row = cards.overview([(self.klass, self.term)])[0]
        self.assertEqual((row.students, row.subjects, row.complete), (3, 3, 1))
        self.assertEqual(row.state, "started")

    def test_fee_hold(self):
        settings = cards.settings_for(self.school.pk)
        owed = cards.owed_by_student([self.ada])[self.ada.pk]
        self.assertEqual(owed, Decimal("50000"))
        self.assertTrue(cards.is_held(owed, settings))
        settings.hold_allowance = Decimal("50000")
        self.assertFalse(cards.is_held(owed, settings))
        settings.hold_for_fees = False
        settings.hold_allowance = Decimal("0")
        self.assertFalse(cards.is_held(owed, settings))


class AccessTests(ResultsTestCase):
    def test_capabilities_and_nav(self):
        self.assertIn(Capability.MANAGE_RESULTS, capabilities_for(Role.PRINCIPAL))
        self.assertNotIn(Capability.VIEW_RESULTS, capabilities_for(Role.BURSAR))
        labels = lambda role, caps: [i.label for s in nav_for(role, "", caps, modules.ALL_KEYS) for i in s.items]
        self.assertIn("Results", labels(Role.PRINCIPAL, {"view_results"}))
        self.assertNotIn("Results", labels(Role.BURSAR, set()))

    def test_bursar_is_refused(self):
        self.client.force_login(self.bursar)
        self.assertEqual(self.client.get(reverse("results:index")).status_code, 403)

    def test_another_schools_class_is_not_found(self):
        self.client.force_login(self.owner)
        url = reverse("results:class", args=[self.other_class.pk, self.other_term.pk])
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_module_switched_off(self):
        SchoolModule.all_objects.create(school=self.school, key="results", enabled=False)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("results:index")).status_code, 403)


class StaffFlowTests(ResultsTestCase):
    def test_index_and_class_pages(self):
        self.client.force_login(self.principal)
        page = self.client.get(reverse("results:index"))
        self.assertContains(page, "Primary 1")
        page = self.client.get(reverse("results:class", args=[self.klass.pk, self.term.pk]))
        self.assertContains(page, "English")
        self.assertContains(page, "Ada Obi")

    def test_entering_marks(self):
        self.client.force_login(self.principal)
        url = reverse("results:scores", args=[self.klass.pk, self.term.pk, self.english.pk])
        self.assertContains(self.client.get(url), "1st Test")
        data = {f"m-{self.ada.pk}-0": "20", f"m-{self.ada.pk}-1": "15", f"m-{self.ada.pk}-2": "50",
                f"m-{self.bola.pk}-0": "18"}
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(Score.all_objects.get(student=self.ada, subject=self.english).marks,
                         ["20", "15", "50"])
        self.assertEqual(Score.all_objects.get(student=self.bola, subject=self.english).marks,
                         ["18", None, None])
        self.assertFalse(Score.all_objects.filter(student=self.chidi).exists())
        # Clearing every box removes the row; a mark over the top is refused.
        data[f"m-{self.bola.pk}-0"] = ""
        data[f"m-{self.ada.pk}-2"] = "61"
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "61 is more than 60", status_code=400)
        data[f"m-{self.ada.pk}-2"] = "50"
        self.client.post(url, data)
        self.assertFalse(Score.all_objects.filter(student=self.bola).exists())

    def test_a_subject_not_taught_in_the_class(self):
        other = Subject.all_objects.create(branch=self.branch, name="French")
        self.client.force_login(self.principal)
        url = reverse("results:scores", args=[self.klass.pk, self.term.pk, other.pk])
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_report_card_comments_ratings_and_pdf(self):
        self.mark(self.ada, self.english, 20, 15, 50)
        self.client.force_login(self.principal)
        url = reverse("results:report", args=[self.klass.pk, self.term.pk, self.ada.pk])
        page = self.client.get(url)
        self.assertContains(page, "Punctuality")
        self.client.post(url, {"days_present": "120", "trait-0": "A", "skill-0": "B",
                               "class_teacher_comment": "Very bright.", "head_comment": "Keep it up."})
        report = StudentReport.all_objects.get(student=self.ada, term=self.term)
        self.assertEqual(report.days_present, 120)
        self.assertEqual(report.ratings, {"Punctuality": "A", "Creativity": "B"})
        self.assertEqual(report.class_teacher_comment, "Very bright.")
        pdf = self.client.get(reverse("results:report_pdf", args=[self.klass.pk, self.term.pk, self.ada.pk]))
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        all_pdf = self.client.get(reverse("results:class_pdf", args=[self.klass.pk, self.term.pk]))
        self.assertTrue(all_pdf.content.startswith(b"%PDF"))

    def test_publish_and_take_back(self):
        self.client.force_login(self.principal)
        url = reverse("results:class", args=[self.klass.pk, self.term.pk])
        self.client.post(url, {"action": "save", "days_opened": "126", "next_term_begins": "2027-01-11"})
        self.client.post(url, {"action": "publish"})
        result = ClassResult.all_objects.get(school_class=self.klass, term=self.term)
        self.assertEqual((result.status, result.days_opened), (ResultStatus.PUBLISHED, 126))
        self.client.post(url, {"action": "unpublish"})
        result.refresh_from_db()
        self.assertEqual(result.status, ResultStatus.DRAFT)

    def test_settings(self):
        self.client.force_login(self.owner)
        url = reverse("results:settings")
        self.assertContains(self.client.get(url), "Score columns")
        data = {
            "remark_style": "words", "show_position": "on", "show_attendance": "on",
            "affective_traits": "Neatness", "psychomotor_skills": "Games",
            "head_title": "Principal", "hold_for_fees": "on", "hold_allowance": "5000",
            "group_id": ["", ""], "group_name": ["Main", "Skills"],
            "group_columns": ["CA 40, Exam 60", "Test 10, Exam 40"],
            "group_subjects_1": [str(self.phonics.pk)],
            "band_min": ["70", "50", "0"], "band_remark": ["Distinction", "Credit", "Pass"],
            "band_letter": ["A", "C", "P"],
        }
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302, getattr(response, "context", {}) and response.context.get("error"))
        groups = list(ScoreGroup.all_objects.filter(school=self.school).order_by("order"))
        self.assertEqual([g.name for g in groups], ["Main", "Skills"])
        self.assertTrue(groups[0].is_default)
        self.assertEqual(list(groups[1].subjects.all()), [self.phonics])
        self.mark(self.ada, self.english, 30, 45)
        self.assertEqual(self.sheet().card_for(self.ada.pk).lines[0].remark, "Distinction")
        settings = cards.settings_for(self.school.pk)
        self.assertEqual((settings.hold_allowance, settings.show_marks_obtained), (Decimal("5000"), False))

    def test_settings_refuses_a_bad_column(self):
        self.client.force_login(self.owner)
        cards.settings_for(self.school.pk)
        data = {"remark_style": "words", "head_title": "Head", "hold_allowance": "0",
                "group_id": [""], "group_name": ["Main"], "group_columns": ["Exam"],
                "band_min": ["0"], "band_remark": ["Pass"], "band_letter": [""]}
        response = self.client.post(reverse("results:settings"), data)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(ScoreGroup.all_objects.get(school=self.school).columns[0]["label"], "1st Test")


class ParentTests(ResultsTestCase):
    def setUp(self):
        super().setUp()
        self.code = parent_services.pay_code_for(self.ada)
        self.mark(self.ada, self.english, 20, 15, 50)
        cards.settings_for(self.school.pk)

    def publish(self):
        ClassResult.all_objects.create(
            branch=self.branch, school_class=self.klass, term=self.term,
            status=ResultStatus.PUBLISHED, published_at=timezone.now(),
        )

    def find(self):
        return self.client.post(reverse("parents:results"), {"code": self.code})

    def test_nothing_without_the_code(self):
        self.publish()
        url = reverse("parents:result", args=[self.ada.pk, self.term.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        response = self.client.post(reverse("parents:results"), {"code": "CD-NOTREAL"})
        self.assertEqual(response.status_code, 404)

    def test_unpublished_results_do_not_show(self):
        self.find()
        page = self.client.get(reverse("parents:results"))
        self.assertContains(page, "No results published yet")
        url = reverse("parents:result", args=[self.ada.pk, self.term.pk])
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_held_until_fees_are_paid(self):
        self.publish()
        self.find()
        url = reverse("parents:result", args=[self.ada.pk, self.term.pk])
        page = self.client.get(url)
        self.assertContains(page, "It opens once the school fees are paid")
        self.assertContains(page, "₦50,000")
        self.assertNotContains(page, "English")
        pdf = self.client.get(reverse("parents:result_pdf", args=[self.ada.pk, self.term.pk]))
        self.assertEqual(pdf.status_code, 302)
        # Pay takes the parent to the pay screen with this child.
        self.assertRedirects(self.client.post(url), reverse("parents:pay"), fetch_redirect_response=False)

        self.pay(self.ada, "50000")
        page = self.client.get(url)
        self.assertContains(page, "English")
        self.assertContains(page, "Excellent")
        pdf = self.client.get(reverse("parents:result_pdf", args=[self.ada.pk, self.term.pk]))
        self.assertTrue(pdf.content.startswith(b"%PDF"))

    def test_school_without_hold(self):
        settings = cards.settings_for(self.school.pk)
        settings.hold_for_fees = False
        settings.save()
        self.publish()
        self.find()
        page = self.client.get(reverse("parents:result", args=[self.ada.pk, self.term.pk]))
        self.assertContains(page, "Excellent")

    def test_another_childs_result_stays_hidden(self):
        self.publish()
        self.find()
        url = reverse("parents:result", args=[self.bola.pk, self.term.pk])
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_module_off(self):
        SchoolModule.all_objects.create(school=self.school, key="results", enabled=False)
        self.publish()
        response = self.find()
        self.assertEqual(response.status_code, 409)
