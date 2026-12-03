"""The Students hub and the Find a student page: who is here and who owes.

Both screens answer the same question the outstanding list does -- what each child
owes -- so both go through one ``fees.load`` over the roster they show, never one
lookup per child. Everything is tenant-scoped by the managers: a principal sees
their campus, a proprietor every campus.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from django.db.models import Count, Q

from apps.academics.models import Class, Level

from . import fees
from .models import Student, StudentStatus

ZERO = Decimal("0")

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


def _class_sort_key(klass) -> tuple:
    """Number order inside a band: Pre-KG, KG 1, KG 2 ... Primary 2 before Primary 10.

    Taken from the name, so the chips are in order even where a school never set
    each class's position in its level.
    """
    name = klass.display_name
    number = re.search(r"\d+", name)
    return (int(number.group()) if number else 0, name)


def classes_with_counts() -> list[dict]:
    """Every active class the caller can see, with its active roll, grouped by band."""
    classes = list(
        Class.objects.filter(is_active=True).annotate(
            roll=Count("students", filter=Q(students__status=StudentStatus.ACTIVE))
        )
    )
    groups = []
    for level, label in LEVEL_GROUPS:
        members = sorted((k for k in classes if k.level == level), key=_class_sort_key)
        if members:
            groups.append({"label": label, "classes": members})
    return groups


def class_list(groups: list[dict], wanted, rows: list[StudentRow]) -> dict:
    """The class picker and the chosen class's students, from rows already priced.

    ``wanted`` is the ``?class=`` value; without a valid one, the first class with
    anyone in it is shown.
    """
    classes = [klass for group in groups for klass in group["classes"]]
    by_pk = {str(klass.pk): klass for klass in classes}
    chosen = by_pk.get(str(wanted or "")) or next((k for k in classes if k.roll), None)
    members = sorted(
        (row for row in rows if chosen and row.student.school_class_id == chosen.pk),
        key=lambda row: (row.student.last_name.lower(), row.student.first_name.lower()),
    )
    return {
        "class_groups": groups,
        "chosen": chosen,
        "rows": members,
        "owing_count": sum(1 for row in members if row.owes),
    }


def student_overview() -> dict:
    """What the phone Students hub shows: the term at a glance, and every active
    student priced once (``rows``) for the class list beneath it."""
    rows = rows_for(_active())
    priced = [row for row in rows if row.position.is_priced or row.position.arrears]
    terms = {row.position.term for row in rows if row.position.term is not None}
    return {
        "student_total": len(rows),
        "owing_count": sum(1 for row in rows if row.owes),
        "paid_count": sum(1 for row in priced if not row.owes),
        "term": next(iter(terms)) if len(terms) == 1 else None,
        "rows": rows,
    }
