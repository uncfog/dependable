"""Creating a school, its first campus and its owner: the one routine for it.

Two callers: the Pioneer approval in the admin (``apps.founding.approval``),
which is how a new school arrives today, and the public signup form, which is
switched off unless ``PUBLIC_SIGNUP_ENABLED`` is set. Either way it all happens
in one transaction, so there is never a school nobody can sign in to.
"""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.db import transaction

from apps.accounts.invites import set_random_password, unique_username
from apps.schools.models import Branch, School

DEFAULT_BRANCH_NAME = "Main Campus"


@transaction.atomic
def create_school_with_owner(
    *, school_name: str, email: str, first_name: str, last_name: str = "",
    town: str = "", state: str = "", city: str = "", student_band: str = "", sections=None, password: str | None = None,
    contact_phone: str = "", username: str | None = None,
):
    """Create the school, its first branch and the owner. Returns all three.

    With no ``password`` the owner gets a long random one nobody knows, and must
    choose their own from the set-password link they are emailed.
    """
    from .roles import Role

    User = get_user_model()
    school = School.all_objects.create(
        name=school_name,
        contact_email=email,
        contact_phone=contact_phone,
        town=" ".join((town or "").split()),
        student_band=student_band or "",
    )
    branch = Branch.all_objects.create(
        school=school, name=DEFAULT_BRANCH_NAME, state=(state or "")[:120], city=(city or "")[:120],
    )
    if sections:
        from apps.academics.curriculum import create_classes

        # One class per rung: a school that has not told us its arms gets
        # "SSS 1", not a guess at "SSS 1 Arts" and "SSS 1 Science".
        create_classes(school, branch, sections, streams=False)
    owner = User(
        username=username or unique_username(email),
        email=email,
        first_name=first_name[:150],
        last_name=last_name[:150],
        role=Role.SCHOOL_OWNER,
        school=school,
        # Deliberately no branch: an owner sees every campus, and pinning
        # them to the first one would narrow them the day they open a second.
        branch=None,
        job_title="Proprietor",
    )
    if password:
        owner.set_password(password)
    else:
        set_random_password(owner)
    owner.save()
    return school, branch, owner
