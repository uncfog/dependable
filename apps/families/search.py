"""Finding children to put in a family, by name or admission number.

Read through the tenant-scoped ``Student.objects``, so a principal only ever finds
their own campus's children and the owner finds every campus. Each result says
whether the child is already in a family, because a child can be in only one.

A person still makes every link: this only finds children. Nothing here suggests
who is related to whom.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.db.models import Prefetch, Q

from apps.students.models import Student, StudentStatus

from .models import FamilyMembership

MIN_LENGTH = 2
LIMIT = 20


@dataclass(frozen=True)
class Found:
    student: Student
    family: object | None  # the family they are in now, if any

    def as_json(self, *, show_campus: bool) -> dict:
        s = self.student
        return {
            "id": s.pk,
            "name": s.full_name,
            "surname": s.last_name,
            "admission_number": s.admission_number,
            "class": s.school_class.display_name if s.school_class_id else "",
            "campus": s.branch.name if show_campus else "",
            "parent_name": s.parent_name,
            "parent_phone": s.parent_phone,
            "parent_email": s.parent_email,
            "family": (
                {"name": self.family.name, "url": self.family.get_absolute_url()}
                if self.family is not None else None
            ),
        }


def _with_family(students) -> list[Found]:
    students = students.select_related("school_class", "branch").prefetch_related(
        Prefetch(
            "family_memberships",
            queryset=FamilyMembership.all_objects.filter(ended_at__isnull=True).select_related("family"),
            to_attr="current_memberships",
        )
    )
    return [
        Found(s, s.current_memberships[0].family if s.current_memberships else None)
        for s in students
    ]


def find(query: str) -> list[Found]:
    """Active children matching every word typed, in name or admission number."""
    query = (query or "").strip()
    if len(query) < MIN_LENGTH:
        return []
    students = Student.objects.filter(status=StudentStatus.ACTIVE)
    for word in query.split():
        students = students.filter(
            Q(first_name__icontains=word) | Q(last_name__icontains=word)
            | Q(other_names__icontains=word) | Q(admission_number__icontains=word)
        )
    return _with_family(students.order_by("last_name", "first_name", "pk")[:LIMIT])


def chosen(ids) -> list[Found]:
    """The children picked so far, in the order picked, skipping any this account cannot see."""
    wanted = []
    for value in ids:
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if number not in wanted:
            wanted.append(number)
    if not wanted:
        return []
    found = {f.student.pk: f for f in _with_family(
        Student.objects.filter(status=StudentStatus.ACTIVE, pk__in=wanted)
    )}
    return [found[pk] for pk in wanted if pk in found]
