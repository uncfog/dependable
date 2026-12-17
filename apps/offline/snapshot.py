"""The copy of the school a device keeps for working offline.

Built under the signed-in user's tenant scope, so a campus's staff get their
campus only, and filtered by capability: no students without ``view_students``,
no money without ``view_payments``. Nothing about parent payments online, bank
accounts, bank alerts, staff or users is ever included.
"""

from __future__ import annotations

from django.conf import settings
from django.utils import timezone

from apps.academics.models import Class, Level
from apps.core.permissions import Capability, capabilities_of
from apps.fees.models import AdjustmentKind, Term
from apps.payments.models import Payment, PaymentLabel, PaymentStatus
from apps.payments.record import METHODS
from apps.schools.models import Branch
from apps.students import fees
from apps.students.models import Sex, Student, StudentStatus

from .models import SyncConflict
from .sync import KINDS, version_of


def _money(value) -> str:
    return f"{value:.2f}"


def build(user) -> dict:
    caps = capabilities_of(user)
    can = lambda cap: cap in caps  # noqa: E731
    branches = list(Branch.objects.filter(is_active=True).order_by("name"))
    terms = list(Term.objects.filter(is_current=True))
    data = {
        "generated_at": timezone.now().isoformat(),
        "user": {"id": user.pk, "name": user.get_full_name() or user.get_username(), "role": user.role},
        "school": {"id": user.school_id, "name": user.school.name if user.school_id else ""},
        "policy": {
            "session_days": settings.OFFLINE_SESSION_DAYS,
            "lock_minutes": settings.OFFLINE_LOCK_MINUTES,
            "pin_attempts": settings.OFFLINE_PIN_ATTEMPTS,
        },
        "can": {kind: has for kind, (cap, _h) in KINDS.items() for has in [can(cap)]},
        "branches": [{"id": b.pk, "name": b.name} for b in branches],
        "terms": [{"id": t.pk, "branch": t.branch_id, "name": t.name} for t in terms],
        "choices": {
            "levels": [[v, label] for v, label in Level.choices],
            "sex": [[v, label] for v, label in Sex.choices],
            "student_status": [[v, label] for v, label in StudentStatus.choices],
            "methods": [[str(v), label] for v, label in METHODS],
            "labels": [[v, label] for v, label in PaymentLabel.choices],
            "adjustments": [[v, label] for v, label in AdjustmentKind.choices if v != AdjustmentKind.OPENING_BALANCE],
        },
        "classes": [], "students": [], "payments": [], "report": None,
        # Offline edits that met a newer change: for the school's admins to check.
        "conflicts_to_check": (
            SyncConflict.objects.filter(reviewed_at__isnull=True).count()
            if can(Capability.MANAGE_STUDENTS) else None
        ),
    }
    if can(Capability.VIEW_ACADEMICS) or can(Capability.VIEW_STUDENTS):
        data["classes"] = [
            {"id": c.pk, "branch": c.branch_id, "name": c.name, "level": c.level,
             "year_in_level": c.year_in_level, "stream": c.stream, "display": c.display_name,
             "is_active": c.is_active, "version": version_of(c)}
            for c in Class.objects.order_by("branch_id", "level", "year_in_level", "name", "stream")
        ]
    if not can(Capability.VIEW_STUDENTS):
        return data

    students = list(Student.objects.select_related("school_class", "branch").order_by("last_name", "first_name"))
    schedule = fees.load([s for s in students if s.status == StudentStatus.ACTIVE]) if can(Capability.VIEW_PAYMENTS) else None
    for s in students:
        row = {
            "id": s.pk, "version": version_of(s), "branch": s.branch_id,
            "school_class": s.school_class_id, "class_name": s.school_class.display_name if s.school_class_id else "",
            "admission_number": s.admission_number, "first_name": s.first_name, "last_name": s.last_name,
            "other_names": s.other_names, "full_name": s.full_name, "sex": s.sex,
            "date_of_birth": s.date_of_birth.isoformat() if s.date_of_birth else "",
            "date_admitted": s.date_admitted.isoformat() if s.date_admitted else "",
            "status": s.status, "parent_name": s.parent_name, "parent_phone": s.parent_phone,
            "parent_phone_alt": s.parent_phone_alt, "parent_email": s.parent_email, "address": s.address,
        }
        if schedule is not None and s.status == StudentStatus.ACTIVE:
            position = schedule.position_for(s)
            row["balance"] = {
                "expected": _money(position.expected), "paid": _money(position.paid),
                "owed": _money(position.total_owed), "priced": position.is_priced,
            }
        data["students"].append(row)

    if can(Capability.VIEW_PAYMENTS):
        recent = (
            Payment.objects.exclude(status=PaymentStatus.VOID)
            .select_related("student").order_by("-date_paid", "-id")[: settings.OFFLINE_RECENT_PAYMENTS]
        )
        data["payments"] = [
            {"id": p.pk, "receipt_number": p.receipt_number, "student": p.student_id,
             "student_name": p.student.full_name, "amount": _money(p.amount),
             "date_paid": p.date_paid.isoformat(), "method": p.method, "label": p.label,
             "status": p.status, "reference": p.reference, "note": p.note}
            for p in recent
        ]
        from apps.reports import reporting

        by_class = reporting.collection_by_class(reporting.resolve_scope())
        data["report"] = {
            "expected": _money(by_class["expected_total"]), "collected": _money(by_class["collected_total"]),
            "percent": by_class["percent"],
            "rows": [
                {"label": r["label"], "sublabel": r["sublabel"], "students": r["students"], "owing": r["owing"],
                 "expected": _money(r["expected"]), "collected": _money(r["collected"]), "percent": r["percent"]}
                for r in by_class["rows"]
            ],
        }
    return data
