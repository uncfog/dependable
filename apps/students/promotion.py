"""Promote a class: move its students up a class at the start of a new session.

The rules, and why each one is there:

* **Only in a 1st Term, once it is current.** A child's class for a term is recorded
  when the term becomes current (:mod:`apps.fees.enrolment`), and the current term's
  record follows the child's class. Promoting in the 1st Term therefore moves the
  child for the new session and leaves every term of the old session billed through
  the class they were actually in. Promoting any earlier would re-price the term
  that is ending.
* **Once per child per term.** A child already moved this term is shown as moved and
  cannot be moved again, so pressing the button twice, or promoting JSS 1 into JSS 2
  and then JSS 2 into JSS 3, never carries anyone two classes.
* **Same campus only.** The destination is a class at the same campus.
* **Debts carry over by themselves.** Nothing is copied: the old session's terms stay
  on each child's ledger in their old class, and what is unpaid shows as arrears.
* **Graduating leaves the roll.** The student is marked Graduated, and their record
  for this new 1st Term (made when it started, in their old class) is removed, so
  they are not charged for a session they are not attending. A student who already
  has a payment or an adjustment in this term cannot be graduated here: that money
  belongs to a term they are being charged for.
* **All or nothing**, and undoable while the term is still current, provided nobody
  in it has been moved or changed since.

Every promotion and every undo is written to the audit log.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone

from apps.academics.models import Class
from apps.audit.models import Category
from apps.audit.recording import record
from apps.fees.models import StudentFeeAdjustment, StudentTermEnrolment, Term, TermSequence

from .models import ClassPromotion, PromotionMove, Student, StudentStatus


class PromotionError(Exception):
    """A promotion that cannot be made as asked. The message is for the person."""


def current_term(branch_id) -> Term | None:
    return Term.all_objects.filter(branch_id=branch_id, is_current=True).first()


def blocker(term: Term | None) -> str:
    """Why nothing can be promoted at this campus right now, or ``""``."""
    if term is None:
        return (
            "There is no current term at this campus. Set the new session's "
            "1st Term as current, then promote."
        )
    if term.sequence != TermSequence.FIRST:
        return (
            f"{term.name} is the current term. Promote at the start of a new session: "
            "set its 1st Term as current first, so this session's fees stay billed "
            "through the classes students were in."
        )
    return ""


def next_class(klass: Class, classes) -> Class | None:
    """The class one rung up the ladder at the same campus, or ``None`` at the top.

    The next (level, year) above this one. Among several arms there, the one with
    the same arm name; otherwise the first, which the person can change.
    """
    above = sorted(
        (
            other for other in classes
            if other.branch_id == klass.branch_id
            and other.is_active
            and (other.level, other.year_in_level) > (klass.level, klass.year_in_level)
        ),
        key=lambda other: (other.level, other.year_in_level, other.stream, other.name),
    )
    if not above:
        return None
    rung = (above[0].level, above[0].year_in_level)
    same_rung = [other for other in above if (other.level, other.year_in_level) == rung]
    return next((o for o in same_rung if o.stream == klass.stream), same_rung[0])


def money_this_term(student_ids, term) -> set[int]:
    """Students with a payment (not voided) or an adjustment in ``term``."""
    from django.apps import apps as django_apps

    found = set(
        StudentFeeAdjustment.all_objects.filter(
            student_id__in=student_ids, term=term
        ).values_list("student_id", flat=True)
    )
    if django_apps.is_installed("apps.payments"):
        from apps.payments.models import Payment, PaymentStatus

        found |= set(
            Payment.all_objects.filter(student_id__in=student_ids, term=term)
            .exclude(status=PaymentStatus.VOID)
            .values_list("student_id", flat=True)
        )
    return found


@dataclass
class Candidate:
    student: Student
    moved_already: bool = False
    has_money_this_term: bool = False

    @property
    def can_graduate(self) -> bool:
        return not self.moved_already and not self.has_money_this_term


@dataclass
class Plan:
    """What the screen shows for one class before anything is moved."""

    from_class: Class
    term: Term | None
    blocker: str
    suggested: Class | None
    destinations: list = field(default_factory=list)
    candidates: list = field(default_factory=list)


def plan_for(from_class: Class) -> Plan:
    term = current_term(from_class.branch_id)
    classes = list(Class.objects.filter(branch_id=from_class.branch_id, is_active=True))
    students = list(
        Student.objects.filter(school_class=from_class, status=StudentStatus.ACTIVE)
        .order_by("last_name", "first_name")
    )
    moved = set()
    money = set()
    if term is not None:
        ids = [s.pk for s in students]
        moved = set(
            PromotionMove.all_objects.filter(student_id__in=ids, term=term)
            .values_list("student_id", flat=True)
        )
        money = money_this_term(ids, term)
    return Plan(
        from_class=from_class,
        term=term,
        blocker=blocker(term),
        suggested=next_class(from_class, classes),
        destinations=[k for k in classes if k.pk != from_class.pk],
        candidates=[
            Candidate(s, moved_already=s.pk in moved, has_money_this_term=s.pk in money)
            for s in students
        ],
    )


@transaction.atomic
def promote(*, from_class: Class, to_class: Class | None, student_ids, user) -> ClassPromotion:
    """Move the chosen students of ``from_class`` to ``to_class`` (``None``: graduate).

    Checks everything first and changes nothing unless every chosen student can be
    moved. ``student_ids`` are the students moving; the rest of the class stays.
    """
    term = current_term(from_class.branch_id)
    reason = blocker(term)
    if reason:
        raise PromotionError(reason)
    if to_class is not None:
        if to_class.pk == from_class.pk:
            raise PromotionError("Choose a different class to move them to.")
        if to_class.branch_id != from_class.branch_id or not to_class.is_active:
            raise PromotionError("Students can only move to an active class at the same campus.")

    wanted = {int(pk) for pk in student_ids}
    if not wanted:
        raise PromotionError("Nobody is selected to move.")
    # Locked, so two people pressing the button at once cannot both move a child.
    students = list(
        Student.all_objects.select_for_update()
        .filter(pk__in=wanted)
        .order_by("pk")
    )
    in_class = [
        s for s in students
        if s.school_class_id == from_class.pk and s.status == StudentStatus.ACTIVE
    ]
    if len(in_class) != len(wanted):
        raise PromotionError(
            "Some of the selected students are no longer active in "
            f"{from_class.display_name}. Reload the page and try again."
        )
    already = set(
        PromotionMove.all_objects.filter(student_id__in=wanted, term=term)
        .values_list("student_id", flat=True)
    )
    if already:
        names = ", ".join(s.full_name for s in in_class if s.pk in already)
        raise PromotionError(f"Already moved this term: {names}.")
    if to_class is None:
        paid = money_this_term(wanted, term)
        if paid:
            names = ", ".join(s.full_name for s in in_class if s.pk in paid)
            raise PromotionError(
                f"Cannot graduate {names}: they already have a payment or an "
                f"adjustment in {term.name}. Keep them back, or withdraw them instead."
            )

    remaining = Student.all_objects.filter(
        school_class=from_class, status=StudentStatus.ACTIVE
    ).exclude(pk__in=wanted).count()
    promotion = ClassPromotion.all_objects.create(
        school_id=from_class.school_id,
        branch_id=from_class.branch_id,
        term=term,
        from_class=from_class,
        to_class=to_class,
        moved_count=len(in_class),
        kept_back_count=remaining,
        promoted_by=user,
    )
    for student in in_class:
        PromotionMove.all_objects.create(
            school_id=student.school_id,
            branch_id=student.branch_id,
            promotion=promotion,
            term=term,
            student=student,
            from_class=from_class,
            to_class=to_class,
        )
        if to_class is None:
            student.status = StudentStatus.GRADUATED
            student.save(update_fields=["status", "updated_at"])
            # Recorded into this 1st Term in their old class when it started; they
            # are not attending it, so it must not charge them.
            StudentTermEnrolment.all_objects.filter(student=student, term=term).delete()
        else:
            student.school_class = to_class
            # Saving moves their record for this term to the new class too.
            student.save(update_fields=["school_class", "updated_at"])

    record(
        action="classpromotion.graduated" if to_class is None else "classpromotion.promoted",
        category=Category.ACCESS,
        target_type="classpromotion",
        target_id=promotion.pk,
        target_label=str(promotion),
        school_id=promotion.school_id,
        branch_id=promotion.branch_id,
        changes={
            "from_class": from_class.display_name,
            "to_class": to_class.display_name if to_class else "Graduated",
            "term": str(term),
            "students": [s.full_name for s in in_class],
            "kept_back": remaining,
        },
    )
    return promotion


@transaction.atomic
def undo(promotion: ClassPromotion, *, user) -> int:
    """Put everyone a promotion moved back where they were. Returns how many.

    Only while its term is still current, and only if every one of them is still
    exactly where the promotion left them -- otherwise nothing is changed.
    """
    promotion = ClassPromotion.all_objects.select_for_update().get(pk=promotion.pk)
    if promotion.undone_at is not None:
        raise PromotionError("That promotion has already been undone.")
    if not promotion.term.is_current:
        raise PromotionError(
            f"{promotion.term} is no longer the current term, so this promotion "
            "can no longer be undone here."
        )
    moves = list(promotion.moves.select_related("student"))
    students = {
        s.pk: s for s in Student.all_objects.select_for_update().filter(
            pk__in=[m.student_id for m in moves]
        )
    }
    changed = []
    for move in moves:
        student = students[move.student_id]
        if promotion.graduated:
            still = student.status == StudentStatus.GRADUATED and student.school_class_id == move.from_class_id
        else:
            still = student.status == StudentStatus.ACTIVE and student.school_class_id == move.to_class_id
        if not still:
            changed.append(student.full_name)
    if changed:
        raise PromotionError(
            "Cannot undo: these students have been changed since — "
            + ", ".join(changed)
            + ". Edit them one at a time instead."
        )

    for move in moves:
        student = students[move.student_id]
        if promotion.graduated:
            student.status = StudentStatus.ACTIVE
            # Active again with no record for this term: saving records them for it.
            student.save(update_fields=["status", "updated_at"])
        else:
            student.school_class_id = move.from_class_id
            student.save(update_fields=["school_class", "updated_at"])
    promotion.moves.all().delete()
    promotion.undone_at = timezone.now()
    promotion.undone_by = user
    promotion.save(update_fields=["undone_at", "undone_by", "updated_at"])
    record(
        action="classpromotion.undone",
        category=Category.ACCESS,
        target_type="classpromotion",
        target_id=promotion.pk,
        target_label=str(promotion),
        school_id=promotion.school_id,
        branch_id=promotion.branch_id,
        changes={"students": [students[m.student_id].full_name for m in moves]},
    )
    return len(moves)
