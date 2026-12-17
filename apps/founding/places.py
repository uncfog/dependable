"""How many founding places are left, and what the button says about it."""

from __future__ import annotations

from .models import HOLDS_A_PLACE, PioneerApplication, PioneerSettings

SUFFIX = "setup done for you"


def places_taken() -> int:
    """Approved schools, onboarded ones included. Approval is what takes a place."""
    return PioneerApplication.objects.filter(status__in=HOLDS_A_PLACE).count()


def places_left(settings: PioneerSettings | None = None) -> int:
    total = (settings or PioneerSettings.load()).total_places
    return max(0, total - places_taken())


def button(left: int | None = None) -> dict:
    """The button's text and the line under it."""
    total = PioneerSettings.load().total_places
    left = places_left() if left is None else left
    if left <= 0:
        return {"label": "Join the waitlist", "line": f"Next group opens soon · {SUFFIX}", "left": 0, "waitlist": True}
    if left >= total:
        line = f"Only {total} schools this term · {SUFFIX}"
    elif left == 2:
        line = f"Last 2 places · {SUFFIX}"
    else:
        line = f"{left} of {total} places left · {SUFFIX}"
    return {"label": "Join the Pioneers", "line": line, "left": left, "waitlist": False}
