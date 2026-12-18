"""Finding a child by the parent's phone number, the child's name and class.

The pay code is still there as a backup. No code is sent to the phone (no SMS):
instead three things must agree, so a stranger who only has a parent's number,
which is not secret, finds nothing:

* the phone number the school has on file for the child (main or other number),
* the child's class, picked from the school's own list,
* the child's name: one typed name matches the child's first name (or another
  given name), ignoring capitals, accents and small spelling slips ("Chidera"
  for "Chiderah"). The surname alone is not enough: it is usually the parent's
  too, so it would find every brother and sister in the class.

A miss always reads the same, whichever part was wrong. A match shows only the
child's name and class to confirm; the fees show on the pay screen after that.
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

from apps.academics.models import Class
from apps.schools.models import Branch, School
from apps.students.models import Student, StudentStatus
from apps.students.validators import normalise_phone

#: How alike two names must be to count as the same (1.0 is identical).
#: 0.8 lets one slip through in a name of five or more letters.
NAME_LIKENESS = 0.8

NOT_FOUND = (
    "We couldn't find a child with those details. Check the phone number your "
    "school has for you, the name and the class, or use the pay code on the fee slip."
)


def _tokens(text: str) -> list[str]:
    plain = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return [t for t in re.split(r"[^a-z]+", plain.lower()) if len(t) >= 2]


def _alike(a: str, b: str) -> bool:
    if a == b:
        return True
    if min(len(a), len(b)) < 4:
        return False
    return SequenceMatcher(None, a, b).ratio() >= NAME_LIKENESS


def names_match(typed: str, student: Student) -> bool:
    """One typed name matches one of the child's given names (not the surname)."""
    theirs = _tokens(" ".join((student.first_name, student.other_names)))
    return any(_alike(mine, name) for mine in _tokens(typed) for name in theirs)


def class_choices(school: School) -> list[tuple[int, str]]:
    """The school's classes that have active children, in class order."""
    ids = (
        Student.all_objects.filter(school=school, status=StudentStatus.ACTIVE)
        .values_list("school_class_id", flat=True).distinct()
    )
    classes = Class.all_objects.filter(pk__in=ids).select_related("branch")
    several_campuses = Branch.all_objects.filter(school=school).count() > 1
    return [
        (c.pk, f"{c.display_name} · {c.branch.name}" if several_campuses else c.display_name)
        for c in classes
    ]


def find_children(school: School, phone: str, name: str, class_id) -> list[Student]:
    """The active children at ``school`` that match all three, or ``[]``."""
    phone = normalise_phone(phone)
    if len(phone) < 10 or not _tokens(name):
        return []
    try:
        class_id = int(class_id)
    except (TypeError, ValueError):
        return []
    candidates = Student.all_objects.filter(
        school=school, school_class_id=class_id, status=StudentStatus.ACTIVE,
    ).select_related("school_class", "school")
    return [
        s for s in candidates
        if phone in (normalise_phone(s.parent_phone), normalise_phone(s.parent_phone_alt))
        and names_match(name, s)
    ]
