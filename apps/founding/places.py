"""How many founding places are left, and what the button says about it.

A place is taken when a school pays: a slot fee matched to a Pioneer
application (slot paid, approved or onboarded), or a go-live payment matched to
a school that started setup itself (live). Nobody holds a place for free.
"""

from __future__ import annotations

from .models import HOLDS_A_PLACE, GoLive, GoLiveStatus, PioneerApplication, PioneerSettings

SUFFIX = "setup done for you"


def places_taken() -> int:
    """Paid Pioneer applications, and Start setup schools that are live."""
    return (
        PioneerApplication.objects.filter(status__in=HOLDS_A_PLACE).count()
        + GoLive.objects.filter(status=GoLiveStatus.LIVE).count()
    )


def places_left(settings: PioneerSettings | None = None) -> int:
    total = (settings or PioneerSettings.load()).total_places
    return max(0, total - places_taken())


def _when(date) -> str:
    return f"{date.day} {date:%B}"


def button(left: int | None = None) -> dict:
    """The button's text, where it goes, and the line under it.

    With Start setup open it leads to Start setup; otherwise to the Pioneers
    form. Full, or past the group's close date: the waitlist, with the next
    opening date if one is set.
    """
    from django.urls import reverse

    from .services import cohort_closed

    settings = PioneerSettings.load()
    total = settings.total_places
    left = places_left(settings) if left is None else left
    if left <= 0 or cohort_closed(settings=settings):
        opens = settings.next_cohort_opens_on
        line = f"Next group opens {_when(opens)}" if opens else "Next group opens soon"
        return {
            "label": "Join the waitlist", "line": f"{line} · {SUFFIX}", "left": max(left, 0),
            "waitlist": True, "href": reverse("founding:apply"),
        }
    if left >= total:
        line = f"Only {total} schools this term · {SUFFIX}"
    elif left == 2:
        line = f"Last 2 places · {SUFFIX}"
    else:
        line = f"{left} of {total} places left · {SUFFIX}"
    if settings.self_service_open:
        return {"label": "Start setup", "line": line, "left": left, "waitlist": False, "href": reverse("core:signup")}
    return {"label": "Join the Pioneers", "line": line, "left": left, "waitlist": False, "href": reverse("founding:apply")}
