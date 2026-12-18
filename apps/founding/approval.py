"""Approving a Pioneer application: the only place a school is made from one.

Approve needs the slot fee marked paid first; paying is what took the founding
place. In one transaction it creates the School, its first campus and its first
admin (the owner), links them to the application, and marks it onboarded.

This is the old way in (the Pioneers form). The new way, Start setup, has no
approval: a matched payment makes the school live (golive.py).
After the transaction commits, the owner is sent the welcome email with a link
to choose a password. The application itself never signs in to anything.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from apps.schools.models import StudentBand

from .models import PioneerApplication, Status


class ApprovalError(Exception):
    """Why an application can't be approved, in words for the admin."""


@dataclass(frozen=True)
class Approved:
    application: PioneerApplication
    school: object
    owner: object
    emailed: bool


def _band(students: int) -> str:
    if students < 100:
        return StudentBand.UNDER_100
    if students <= 300:
        return StudentBand.UP_TO_300
    if students <= 600:
        return StudentBand.UP_TO_600
    return StudentBand.OVER_600


def approve(application_id: int, *, email: str = "", note: str = "") -> Approved:
    """Create the school and its first admin from a slot-paid application."""
    from apps.core.emails import send_welcome_email
    from apps.core.school_setup import create_school_with_owner

    User = get_user_model()
    with transaction.atomic():
        app = PioneerApplication.objects.select_for_update().get(pk=application_id)
        if app.school_id is not None or app.status in (Status.APPROVED, Status.ONBOARDED):
            raise ApprovalError(f"{app.school_name} is already approved.")
        if app.status != Status.SLOT_PAID:
            raise ApprovalError(f"{app.school_name}: mark the slot fee paid before approving.")
        # The place was taken when the slot fee was paid (places.py), so there
        # is nothing to count here.
        email = (email or app.email or "").strip()
        if not email:
            raise ApprovalError(f"{app.school_name} gave no email. Enter one for their first admin.")
        if User.objects.filter(email__iexact=email).exists():
            raise ApprovalError(f"An account with {email} already exists. Use another email for {app.school_name}.")

        first, _, last = " ".join(app.contact_name.split()).partition(" ")
        school, branch, owner = create_school_with_owner(
            school_name=app.school_name, email=email, first_name=first, last_name=last,
            town=app.location, state=app.state, city=app.city, student_band=_band(app.number_of_students), contact_phone=app.phone[:20],
        )
        now = timezone.now()
        app.status = Status.APPROVED
        app.approved_at = now
        app.school = school
        if not app.email:
            app.email = email
        app.add_note(f"Approved{': ' + note if note else ''} (by admin). School and first admin created.")
        # The school exists and its admin can be reached: that is onboarded.
        app.status = Status.ONBOARDED
        app.onboarded_at = now
        app.save()

    emailed = send_welcome_email(school, branch, owner, set_password=True)
    return Approved(app, school, owner, emailed)
