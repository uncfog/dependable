"""Promote a class: the rules in students.promotion and the screen in front of them.

The money is the point. A promotion must move children into their new class for the
new session without re-pricing a single term of the old one, carry what they still
owe, never move anyone twice, and be undoable.
"""

from __future__ import annotations

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.academics.models import Class, Level
from apps.audit.models import AuditEvent
from apps.core.roles import Role
from apps.core.tenancy import scope_to
from apps.fees.models import (
    FeeComponent,
    FeeStructure,
    StudentFeeAdjustment,
    StudentTermEnrolment,
    Term,
    TermSequence,
)
from apps.payments.models import Payment, PaymentStatus
from apps.schools.models import Branch, School, SchoolStatus

from . import fees, promotion
from .models import ClassPromotion, PromotionMove, Sex, Student, StudentStatus

User = get_user_model()


class PromotionTestCase(TestCase):
    """One school, two campuses. North runs JSS 1 to SSS 1 (two arms).

    The 2025/2026 Third Term is current when the students are enrolled, so each of
    them is on record in JSS 1 for it at 40,000. ``start_new_session`` then makes the
    2026/2027 First Term current, when JSS 1 costs 50,000 and JSS 2 costs 60,000.
    """

    @classmethod
    def setUpTestData(cls):
        cls.school = School.all_objects.create(name="Alpha", status=SchoolStatus.ACTIVE)
        cls.north = Branch.all_objects.create(school=cls.school, name="North")
        cls.south = Branch.all_objects.create(school=cls.school, name="South")

        def klass(name, level, year, branch=None, stream=""):
            return Class.all_objects.create(
                branch=branch or cls.north, name=name, level=level,
                year_in_level=year, stream=stream,
            )

        cls.jss1 = klass("JSS 1", Level.JUNIOR_SECONDARY, 1)
        cls.jss2 = klass("JSS 2", Level.JUNIOR_SECONDARY, 2)
        cls.jss3 = klass("JSS 3", Level.JUNIOR_SECONDARY, 3)
        cls.sss1_arts = klass("SSS 1", Level.SENIOR_SECONDARY, 1, stream="Arts")
        cls.sss1_science = klass("SSS 1", Level.SENIOR_SECONDARY, 1, stream="Science")
        cls.south_jss2 = klass("JSS 2", Level.JUNIOR_SECONDARY, 2, branch=cls.south)

        cls.old_term = Term.all_objects.create(
            branch=cls.north, name="Third Term 2025/2026", academic_year="2025/2026",
            sequence=TermSequence.THIRD, is_current=True,
        )
        cls.new_term = Term.all_objects.create(
            branch=cls.north, name="First Term 2026/2027", academic_year="2026/2027",
            sequence=TermSequence.FIRST, is_current=False,
        )
        cls.price(cls.jss1, cls.old_term, "40000")
        cls.price(cls.jss1, cls.new_term, "50000")
        cls.price(cls.jss2, cls.new_term, "60000")

        cls.owner = User.objects.create_user(
            "owner", password="pw", role=Role.SCHOOL_OWNER, school=cls.school
        )
        cls.principal = User.objects.create_user(
            "principal", password="pw", role=Role.PRINCIPAL, school=cls.school,
            branch=cls.north,
        )
        cls.south_principal = User.objects.create_user(
            "south", password="pw", role=Role.PRINCIPAL, school=cls.school,
            branch=cls.south,
        )
        cls.bursar = User.objects.create_user(
            "bursar", password="pw", role=Role.BURSAR, school=cls.school, branch=cls.north
        )

    @classmethod
    def price(cls, klass, term, amount):
        structure = FeeStructure.all_objects.create(school_class=klass, term=term)
        FeeComponent.all_objects.create(
            fee_structure=structure, name="School Fees", amount=Decimal(amount)
        )

    def setUp(self):
        # Created per test, while the old term is current, so each is on record for it.
        self.ada = self.student("N/1", "Ada", "Obi")
        self.bola = self.student("N/2", "Bola", "Ade")
        self.chidi = self.student("N/3", "Chidi", "Eze")
        Payment.all_objects.create(
            branch=self.north, student=self.ada, term=self.old_term, amount=Decimal("40000"),
            status=PaymentStatus.CONFIRMED,
        )
        Payment.all_objects.create(
            branch=self.north, student=self.bola, term=self.old_term, amount=Decimal("15000"),
            status=PaymentStatus.CONFIRMED,
        )

    def student(self, number, first, last, klass=None, **extra):
        return Student.all_objects.create(
            school_class=klass or self.jss1, admission_number=number, first_name=first,
            last_name=last, sex=Sex.FEMALE, parent_name="P", parent_phone="08031234567",
            **extra,
        )

    def start_new_session(self):
        self.new_term.is_current = True
        self.new_term.save()
        self.old_term.refresh_from_db()

    def enrolled_class(self, student, term):
        row = StudentTermEnrolment.all_objects.filter(student=student, term=term).first()
        return row.school_class if row else None

    def position(self, student):
        student.refresh_from_db()
        with scope_to(school_id=self.school.pk, branch_id=None, role=Role.SCHOOL_OWNER):
            return fees.position_for(student)

    def statement(self, student):
        student.refresh_from_db()
        with scope_to(school_id=self.school.pk, branch_id=None, role=Role.SCHOOL_OWNER):
            return fees.statement_for(student)


# ===========================================================================
# When it may happen
# ===========================================================================


class WhenTests(PromotionTestCase):
    def test_not_while_the_old_session_is_current(self):
        with self.assertRaisesMessage(promotion.PromotionError, "is the current term"):
            promotion.promote(from_class=self.jss1, to_class=self.jss2,
                              student_ids=[self.ada.pk], user=self.owner)
        self.ada.refresh_from_db()
        self.assertEqual(self.ada.school_class, self.jss1)
        self.assertFalse(ClassPromotion.all_objects.exists())

    def test_not_without_a_current_term(self):
        Term.all_objects.filter(branch=self.north).update(is_current=False)
        with self.assertRaisesMessage(promotion.PromotionError, "no current term"):
            promotion.promote(from_class=self.jss1, to_class=self.jss2,
                              student_ids=[self.ada.pk], user=self.owner)

    def test_not_in_a_second_term(self):
        self.new_term.sequence = TermSequence.SECOND
        self.new_term.save()
        self.start_new_session()
        self.assertIn("1st Term", promotion.blocker(self.new_term))


# ===========================================================================
# Moving up
# ===========================================================================


class PromoteTests(PromotionTestCase):
    def test_everyone_moves_and_the_old_session_is_not_repriced(self):
        self.start_new_session()
        promotion.promote(from_class=self.jss1, to_class=self.jss2,
                          student_ids=[self.ada.pk, self.bola.pk, self.chidi.pk],
                          user=self.owner)

        for child in (self.ada, self.bola, self.chidi):
            child.refresh_from_db()
            self.assertEqual(child.school_class, self.jss2)
            self.assertEqual(self.enrolled_class(child, self.new_term), self.jss2)
            # The term that ended stays billed through JSS 1.
            self.assertEqual(self.enrolled_class(child, self.old_term), self.jss1)

    def test_what_was_owed_carries_over_and_the_new_class_is_charged(self):
        self.start_new_session()
        promotion.promote(from_class=self.jss1, to_class=self.jss2,
                          student_ids=[self.bola.pk], user=self.owner)

        position = self.position(self.bola)
        self.assertEqual(position.expected, Decimal("60000"))     # JSS 2, new term
        self.assertEqual(position.arrears, Decimal("25000"))      # 40,000 - 15,000
        self.assertEqual(position.total_owed, Decimal("85000"))
        old = [line for line in self.statement(self.bola) if line.term == self.old_term][0]
        self.assertEqual(old.school_class, self.jss1)
        self.assertEqual(old.fees, Decimal("40000"))

    def test_a_paid_up_child_carries_nothing(self):
        self.start_new_session()
        promotion.promote(from_class=self.jss1, to_class=self.jss2,
                          student_ids=[self.ada.pk], user=self.owner)

        self.assertEqual(self.position(self.ada).arrears, Decimal("0"))

    def test_someone_kept_back_stays_and_is_counted(self):
        self.start_new_session()
        done = promotion.promote(from_class=self.jss1, to_class=self.jss2,
                                 student_ids=[self.ada.pk, self.bola.pk], user=self.owner)

        self.chidi.refresh_from_db()
        self.assertEqual(self.chidi.school_class, self.jss1)
        self.assertEqual(self.enrolled_class(self.chidi, self.new_term), self.jss1)
        self.assertEqual((done.moved_count, done.kept_back_count), (2, 1))
        self.assertEqual(PromotionMove.all_objects.filter(promotion=done).count(), 2)

    def test_nobody_moves_twice_in_one_term(self):
        self.start_new_session()
        promotion.promote(from_class=self.jss1, to_class=self.jss2,
                          student_ids=[self.ada.pk], user=self.owner)
        # Ada is in JSS 2 now; promoting JSS 2 this term must not carry her on.
        with self.assertRaisesMessage(promotion.PromotionError, "Already moved this term: Ada Obi"):
            promotion.promote(from_class=self.jss2, to_class=self.jss3,
                              student_ids=[self.ada.pk], user=self.owner)
        self.ada.refresh_from_db()
        self.assertEqual(self.ada.school_class, self.jss2)

    def test_all_or_nothing_when_one_child_is_not_in_the_class(self):
        self.start_new_session()
        other = self.student("N/9", "Dami", "Ola", klass=self.jss2)
        with self.assertRaisesMessage(promotion.PromotionError, "no longer active in JSS 1"):
            promotion.promote(from_class=self.jss1, to_class=self.jss2,
                              student_ids=[self.ada.pk, other.pk], user=self.owner)
        self.ada.refresh_from_db()
        self.assertEqual(self.ada.school_class, self.jss1)
        self.assertFalse(ClassPromotion.all_objects.exists())

    def test_a_child_who_has_left_is_not_moved(self):
        self.start_new_session()
        self.chidi.status = StudentStatus.WITHDRAWN
        self.chidi.save()
        with self.assertRaises(promotion.PromotionError):
            promotion.promote(from_class=self.jss1, to_class=self.jss2,
                              student_ids=[self.chidi.pk], user=self.owner)

    def test_the_destination_must_be_another_class_at_the_same_campus(self):
        self.start_new_session()
        with self.assertRaisesMessage(promotion.PromotionError, "same campus"):
            promotion.promote(from_class=self.jss1, to_class=self.south_jss2,
                              student_ids=[self.ada.pk], user=self.owner)
        with self.assertRaisesMessage(promotion.PromotionError, "different class"):
            promotion.promote(from_class=self.jss1, to_class=self.jss1,
                              student_ids=[self.ada.pk], user=self.owner)
        with self.assertRaisesMessage(promotion.PromotionError, "Nobody is selected"):
            promotion.promote(from_class=self.jss1, to_class=self.jss2,
                              student_ids=[], user=self.owner)

    def test_it_is_in_the_audit_log(self):
        self.start_new_session()
        promotion.promote(from_class=self.jss1, to_class=self.jss2,
                          student_ids=[self.ada.pk], user=self.owner)

        event = AuditEvent.all_objects.get(action="classpromotion.promoted")
        self.assertEqual(event.changes["to_class"], "JSS 2")
        self.assertEqual(event.changes["students"], ["Ada Obi"])


# ===========================================================================
# Graduating
# ===========================================================================


class GraduateTests(PromotionTestCase):
    def test_graduates_leave_the_roll_and_are_not_charged_for_the_new_session(self):
        self.start_new_session()
        self.assertEqual(self.enrolled_class(self.bola, self.new_term), self.jss1)
        promotion.promote(from_class=self.jss1, to_class=None,
                          student_ids=[self.bola.pk], user=self.owner)

        self.bola.refresh_from_db()
        self.assertEqual(self.bola.status, StudentStatus.GRADUATED)
        self.assertEqual(self.bola.school_class, self.jss1)
        self.assertIsNone(self.enrolled_class(self.bola, self.new_term))
        # What she still owed from the session she attended is kept.
        lines = self.statement(self.bola)
        old = [line for line in lines if line.term == self.old_term][0]
        self.assertEqual(old.balance, Decimal("25000"))

    def test_not_someone_with_money_in_the_new_term(self):
        self.start_new_session()
        Payment.all_objects.create(
            branch=self.north, student=self.chidi, term=self.new_term,
            amount=Decimal("1000"), status=PaymentStatus.PENDING,
        )
        with self.assertRaisesMessage(promotion.PromotionError, "Cannot graduate Chidi Eze"):
            promotion.promote(from_class=self.jss1, to_class=None,
                              student_ids=[self.chidi.pk, self.ada.pk], user=self.owner)
        self.ada.refresh_from_db()
        self.assertEqual(self.ada.status, StudentStatus.ACTIVE)

    def test_an_adjustment_in_the_new_term_also_stops_it(self):
        self.start_new_session()
        StudentFeeAdjustment.all_objects.create(
            branch=self.north, student=self.chidi, term=self.new_term, kind="discount",
            amount=Decimal("500"), description="x",
        )
        self.assertIn(self.chidi.pk, promotion.money_this_term([self.chidi.pk], self.new_term))

    def test_a_voided_payment_does_not_stop_it(self):
        self.start_new_session()
        Payment.all_objects.create(
            branch=self.north, student=self.chidi, term=self.new_term,
            amount=Decimal("1000"), status=PaymentStatus.VOID,
        )
        promotion.promote(from_class=self.jss1, to_class=None,
                          student_ids=[self.chidi.pk], user=self.owner)
        self.chidi.refresh_from_db()
        self.assertEqual(self.chidi.status, StudentStatus.GRADUATED)


# ===========================================================================
# Undo
# ===========================================================================


class UndoTests(PromotionTestCase):
    def test_undo_puts_everyone_back(self):
        self.start_new_session()
        done = promotion.promote(from_class=self.jss1, to_class=self.jss2,
                                 student_ids=[self.ada.pk, self.bola.pk], user=self.owner)
        self.assertEqual(promotion.undo(done, user=self.owner), 2)

        for child in (self.ada, self.bola):
            child.refresh_from_db()
            self.assertEqual(child.school_class, self.jss1)
            self.assertEqual(self.enrolled_class(child, self.new_term), self.jss1)
        done.refresh_from_db()
        self.assertIsNotNone(done.undone_at)
        self.assertFalse(PromotionMove.all_objects.exists())
        # And they can be promoted again, properly this time.
        promotion.promote(from_class=self.jss1, to_class=self.jss2,
                          student_ids=[self.ada.pk], user=self.owner)

    def test_undoing_a_graduation_puts_them_back_on_the_roll_for_this_term(self):
        self.start_new_session()
        done = promotion.promote(from_class=self.jss1, to_class=None,
                                 student_ids=[self.bola.pk], user=self.owner)
        promotion.undo(done, user=self.owner)

        self.bola.refresh_from_db()
        self.assertEqual(self.bola.status, StudentStatus.ACTIVE)
        self.assertEqual(self.enrolled_class(self.bola, self.new_term), self.jss1)

    def test_not_twice(self):
        self.start_new_session()
        done = promotion.promote(from_class=self.jss1, to_class=self.jss2,
                                 student_ids=[self.ada.pk], user=self.owner)
        promotion.undo(done, user=self.owner)
        with self.assertRaisesMessage(promotion.PromotionError, "already been undone"):
            promotion.undo(done, user=self.owner)

    def test_not_when_someone_has_been_changed_since(self):
        self.start_new_session()
        done = promotion.promote(from_class=self.jss1, to_class=self.jss2,
                                 student_ids=[self.ada.pk, self.bola.pk], user=self.owner)
        self.bola.refresh_from_db()
        self.bola.school_class = self.jss3
        self.bola.save()
        with self.assertRaisesMessage(promotion.PromotionError, "Bola Ade"):
            promotion.undo(done, user=self.owner)
        self.ada.refresh_from_db()
        self.assertEqual(self.ada.school_class, self.jss2)  # nothing was half-undone

    def test_not_once_the_term_has_moved_on(self):
        self.start_new_session()
        done = promotion.promote(from_class=self.jss1, to_class=self.jss2,
                                 student_ids=[self.ada.pk], user=self.owner)
        later = Term.all_objects.create(
            branch=self.north, name="Second Term 2026/2027", academic_year="2026/2027",
            sequence=TermSequence.SECOND, is_current=True,
        )
        self.assertTrue(later.is_current)
        with self.assertRaisesMessage(promotion.PromotionError, "no longer the current term"):
            promotion.undo(done, user=self.owner)


# ===========================================================================
# The next class
# ===========================================================================


class NextClassTests(PromotionTestCase):
    def classes(self):
        return list(Class.all_objects.filter(branch=self.north))

    def test_one_rung_up(self):
        self.assertEqual(promotion.next_class(self.jss1, self.classes()), self.jss2)

    def test_into_an_armed_class_the_first_arm_is_suggested(self):
        self.assertIn(
            promotion.next_class(self.jss3, self.classes()),
            {self.sss1_arts, self.sss1_science},
        )

    def test_an_arm_keeps_its_arm(self):
        sss2_science = Class.all_objects.create(
            branch=self.north, name="SSS 2", level=Level.SENIOR_SECONDARY,
            year_in_level=2, stream="Science",
        )
        Class.all_objects.create(
            branch=self.north, name="SSS 2", level=Level.SENIOR_SECONDARY,
            year_in_level=2, stream="Arts",
        )
        self.assertEqual(promotion.next_class(self.sss1_science, self.classes()), sss2_science)

    def test_the_top_class_graduates(self):
        self.assertIsNone(promotion.next_class(self.sss1_science, self.classes()))

    def test_only_at_the_same_campus_and_active(self):
        self.jss2.is_active = False
        self.jss2.save()
        self.assertEqual(promotion.next_class(self.jss1, self.classes()), self.jss3)


# ===========================================================================
# The screen
# ===========================================================================


class PromoteScreenTests(PromotionTestCase):
    url = reverse("students:promote")

    def post(self, **data):
        return self.client.post(self.url, data)

    def test_a_bursar_may_not(self):
        self.client.force_login(self.bursar)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.post(**{"from": self.jss1.pk}).status_code, 403)

    def test_it_says_why_not_during_the_old_session(self):
        self.client.force_login(self.principal)
        response = self.client.get(self.url, {"from": self.jss1.pk})

        self.assertContains(response, "Not yet.")
        self.assertNotContains(response, 'name="students"')

    def test_the_plan_suggests_the_next_class_and_lists_the_students(self):
        self.start_new_session()
        self.client.force_login(self.principal)
        response = self.client.get(self.url, {"from": self.jss1.pk})

        plan = response.context["plan"]
        self.assertEqual(plan.suggested, self.jss2)
        self.assertEqual(len(response.context["rows"]), 3)
        self.assertContains(response, f'<option value="{self.jss2.pk}" selected>')
        self.assertContains(response, "carries over")      # Bola owes 25,000
        self.assertEqual(response.context["moving_count"], 3)

    def test_posting_moves_the_ticked_students(self):
        self.start_new_session()
        self.client.force_login(self.principal)
        response = self.client.post(self.url, {
            "from": self.jss1.pk, "to": self.jss2.pk,
            "students": [self.ada.pk, self.bola.pk],
        }, follow=True)

        self.assertContains(response, "2 students moved from JSS 1 to JSS 2")
        self.assertContains(response, "1 kept back")
        self.assertContains(response, "Promoted this term")
        self.ada.refresh_from_db()
        self.assertEqual(self.ada.school_class, self.jss2)

    def test_graduating_from_the_screen(self):
        self.start_new_session()
        self.client.force_login(self.principal)
        response = self.client.post(self.url, {
            "from": self.jss1.pk, "to": "graduate", "students": [self.chidi.pk],
        }, follow=True)

        self.assertContains(response, "1 student from JSS 1 graduated.")
        self.chidi.refresh_from_db()
        self.assertEqual(self.chidi.status, StudentStatus.GRADUATED)

    def test_a_refusal_is_shown_and_nothing_moves(self):
        self.client.force_login(self.principal)
        response = self.client.post(self.url, {
            "from": self.jss1.pk, "to": self.jss2.pk, "students": [self.ada.pk],
        }, follow=True)

        self.assertContains(response, "is the current term")
        self.ada.refresh_from_db()
        self.assertEqual(self.ada.school_class, self.jss1)

    def test_another_campus_class_cannot_be_promoted(self):
        self.start_new_session()
        far = self.student("S/1", "Sade", "Uche", klass=self.south_jss2)
        self.client.force_login(self.principal)
        response = self.client.post(self.url, {
            "from": self.south_jss2.pk, "to": self.jss3.pk, "students": [far.pk],
        }, follow=True)

        self.assertContains(response, "Choose the class to promote.")
        far.refresh_from_db()
        self.assertEqual(far.school_class, self.south_jss2)

    def test_a_missing_destination_is_refused(self):
        self.start_new_session()
        self.client.force_login(self.principal)
        response = self.client.post(self.url, {
            "from": self.jss1.pk, "to": "", "students": [self.ada.pk],
        }, follow=True)

        self.assertContains(response, "Choose where they are moving to.")

    def test_undo_from_the_screen(self):
        self.start_new_session()
        self.client.force_login(self.principal)
        done = promotion.promote(from_class=self.jss1, to_class=self.jss2,
                                 student_ids=[self.ada.pk], user=self.principal)
        response = self.client.post(
            reverse("students:promote_undo", args=[done.pk]), follow=True
        )

        self.assertContains(response, "Undone: 1 student back in JSS 1.")
        self.ada.refresh_from_db()
        self.assertEqual(self.ada.school_class, self.jss1)
        again = self.client.post(reverse("students:promote_undo", args=[done.pk]), follow=True)
        self.assertContains(again, "already been undone")

    def test_another_campus_cannot_undo(self):
        self.start_new_session()
        done = promotion.promote(from_class=self.jss1, to_class=self.jss2,
                                 student_ids=[self.ada.pk], user=self.owner)
        self.client.force_login(self.south_principal)
        response = self.client.post(
            reverse("students:promote_undo", args=[done.pk]), follow=True
        )

        self.assertContains(response, "That promotion was not found.")
        self.ada.refresh_from_db()
        self.assertEqual(self.ada.school_class, self.jss2)

    def test_the_hub_links_to_it_for_those_who_may(self):
        self.client.force_login(self.principal)
        self.assertContains(self.client.get(reverse("students:student_list")), self.url)
        self.client.force_login(self.bursar)
        self.assertNotContains(self.client.get(reverse("students:student_list")), self.url)
