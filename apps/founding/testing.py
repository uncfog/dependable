"""Shared by the founding tests."""

from datetime import datetime
from zoneinfo import ZoneInfo

from .models import PioneerApplication, PioneerSettings
from .services import apply_quote


def make_application(name="Bright Future Schools Ltd", students=200, fee=50_000, when=None, **extra):
    when = when or datetime(2026, 12, 16, 12, 0, tzinfo=ZoneInfo("Africa/Lagos"))
    status = extra.pop("status", None)
    app = PioneerApplication(
        school_name=extra.pop("school_name", "Bright Future School"), location="Lagos, Ikeja",
        contact_name=extra.pop("contact_name", "Ada Obi"), phone="08031234567",
        email=extra.pop("email", "ada@example.com"), number_of_students=students,
        average_fee_per_student=fee, terms_per_year=3, how_they_collect_fees="transfer",
        paying_account_name=name, **extra,
    )
    apply_quote(app, now=when)
    if status:
        app.status = status
    app.save()
    PioneerApplication.objects.filter(pk=app.pk).update(created_at=when)
    app.refresh_from_db()
    return app


def close_group():
    """Past the group's close date: the Pioneers form is open again, as the waitlist.

    While the group is open, /founding/ sends everyone to sign-up.
    """
    from datetime import date

    s = PioneerSettings.load()
    s.cohort_closes_on = date(2026, 1, 1)
    s.save()
