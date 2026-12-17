"""Shared by the founding tests."""

from datetime import datetime
from zoneinfo import ZoneInfo

from .models import FoundingApplication
from .services import apply_quote


def make_application(name="Bright Future Schools Ltd", students=200, fee=50_000, when=None, **extra):
    when = when or datetime(2026, 12, 16, 12, 0, tzinfo=ZoneInfo("Africa/Lagos"))
    app = FoundingApplication(
        school_name=extra.pop("school_name", "Bright Future School"), area="Lagos", contact_name="Ada Obi",
        role="proprietor", whatsapp="08031234567", email="ada@example.com", students=students,
        average_fee=fee, parents_pay="transfer", recorded_how="paper", parents_owed=10,
        fees_handled_by="bursar", can_do_setup_call=True, has_alert_email_access=True,
        start_term="Second term", paying_account_name=name, slot_fee_agreed=True, **extra,
    )
    apply_quote(app, now=when)
    app.save()
    FoundingApplication.objects.filter(pk=app.pk).update(created_at=when)
    app.refresh_from_db()
    return app
