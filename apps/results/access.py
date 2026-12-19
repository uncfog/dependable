"""Who may open and mark which class.

Owner and principal (MANAGE_RESULTS) reach every class their scope shows them. A
teacher reaches only what Results › Teachers gives them:

* **Class teacher** (an assignment with no subject): every subject of the class,
  and each child's attendance, ratings and the class teacher's comment.
* **Subject teacher** (an assignment with a subject): that subject's marks in
  that class. They can open the class and read the cards, but not edit reports.

Publishing, the head's comment, the class's days opened and the school's settings
stay with MANAGE_RESULTS. Fee figures show only to accounts that may see fees.
"""

from __future__ import annotations

from collections import defaultdict

from apps.core.permissions import Capability, has_capability

from .models import TeachingAssignment


class Access:
    def __init__(self, user):
        self.user = user
        self.manage = has_capability(user, Capability.MANAGE_RESULTS)
        self.enter = has_capability(user, Capability.ENTER_SCORES)
        self.sees_fees = has_capability(user, Capability.VIEW_FEES)
        self.class_teacher_of: set[int] = set()
        self.subjects_by_class: dict[int, set[int]] = defaultdict(set)
        if not self.manage and getattr(user, "pk", None):
            for class_id, subject_id in TeachingAssignment.objects.filter(
                teacher_id=user.pk
            ).values_list("school_class_id", "subject_id"):
                if subject_id is None:
                    self.class_teacher_of.add(class_id)
                else:
                    self.subjects_by_class[class_id].add(subject_id)

    # -- classes ---------------------------------------------------------------

    @property
    def is_teacher(self) -> bool:
        return not self.manage

    @property
    def class_ids(self) -> set[int]:
        return self.class_teacher_of | set(self.subjects_by_class)

    def classes(self, queryset):
        return queryset if self.manage else queryset.filter(pk__in=self.class_ids)

    def can_open(self, klass) -> bool:
        return self.manage or klass.pk in self.class_ids

    # -- marking ---------------------------------------------------------------

    def can_mark(self, klass, subject) -> bool:
        if not self.enter:
            return False
        if self.manage or klass.pk in self.class_teacher_of:
            return True
        return subject.pk in self.subjects_by_class.get(klass.pk, set())

    def marks_subject_ids(self, klass, subject_ids) -> set[int]:
        """Of ``subject_ids``, the ones this account may mark in ``klass``."""
        return {pk for pk in subject_ids if self.can_mark_id(klass.pk, pk)}

    def can_mark_id(self, class_id, subject_id) -> bool:
        if not self.enter:
            return False
        if self.manage or class_id in self.class_teacher_of:
            return True
        return subject_id in self.subjects_by_class.get(class_id, set())

    def can_edit_report(self, klass) -> bool:
        return self.enter and (self.manage or klass.pk in self.class_teacher_of)
