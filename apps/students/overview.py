"""The Students hub and the Find a student page: who is here and who owes.

Both screens answer the same question the outstanding list does -- what each child
owes -- so both go through one ``fees.load`` over the roster they show, never one
lookup per child. Everything is tenant-scoped by the managers: a principal sees
their campus, a proprietor every campus.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from django.db.models import Count, Q

from apps.academics.models import Class, Level

from . import fees
from .models import Student, StudentStatus

ZERO = Decimal("0")

#: How many rows each hub tab shows before "View all".
TAB_SIZE = 5

#: The class picker's groups, in ladder order.
LEVEL_GROUPS = (
    (Level.NURSERY, "Nursery"),
    (Level.PRIMARY, "Primary"),
    (Level.JUNIOR_SECONDARY, "Junior secondary"),
    (Level.SENIOR_SECONDARY, "Senior secondary"),
)


@dataclass(frozen=True)
class StudentRow:
    student: Student
    position: fees.FeePosition

    @property
    def owed(self) -> Decimal:
        return self.position.total_owed if self.position.is_priced or self.position.arrears else ZERO

    @property
    def owes(self) -> bool:
        return self.owed > ZERO


def _active():
    return Student.objects.filter(status=StudentStatus.ACTIVE).select_related(
        "school_class", "branch"
    )


def rows_for(students) -> list[StudentRow]:
    """Each student with their fee position, from one batch lookup."""
    students = list(students)
    schedule = fees.load(students)
    return [StudentRow(student, schedule.position_for(student)) for student in students]


def classes_with_counts() -> list[dict]:
    """Every active class the caller can see, with its active roll, grouped by band."""
    classes = list(
        Class.objects.filter(is_active=True).annotate(
            roll=Count("students", filter=Q(students__status=StudentStatus.ACTIVE))
        )
    )
    groups = []
    for level, label in LEVEL_GROUPS:
        members = [klass for klass in classes if klass.level == level]
        if members:
            groups.append({"label": label, "classes": members})
    return groups


def student_overview(*, include_families: bool = False) -> dict:
    """What the phone Students hub shows: the term at a glance and three short lists."""
    rows = rows_for(_active())
    priced = [row for row in rows if row.position.is_priced or row.position.arrears]
    owing = sorted((row for row in rows if row.owes), key=lambda r: r.owed, reverse=True)
    terms = {row.position.term for row in rows if row.position.term is not None}
    recent = sorted(rows, key=lambda r: (r.student.date_admitted, r.student.pk), reverse=True)

    family_rows = []
    if include_families:
        from apps.families.balances import owed_by_family
        from apps.families.models import Family

        families = list(Family.objects.all()[:50])
        balances = owed_by_family(families)
        family_rows = sorted(
            (b for b in balances.values() if b.child_count),
            key=lambda b: b.total_owed,
            reverse=True,
        )[:TAB_SIZE]

    return {
        "student_total": len(rows),
        "owing_count": len(owing),
        "paid_count": sum(1 for row in priced if not row.owes),
        "term": next(iter(terms)) if len(terms) == 1 else None,
        "needs_attention": owing[0] if owing else None,
        "owing_top": owing[:TAB_SIZE],
        "recent": recent[:TAB_SIZE],
        "family_rows": family_rows,
        "class_groups": classes_with_counts(),
    }
