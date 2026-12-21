"""Start setup and go live: the new way in, and its approval.

A school that starts setup itself is created in setup mode with a ``GoLive``
row. It imports its students and fees, and the Go live screen prices it from
what it imported: the fees its classes charge this term, added up over its
active students, put through the same ``tier_for`` as every quote. The owner
picks a pass (passes.py) and pays for it. When a bank alert for that amount matches
the school, :func:`make_live` takes a founding place and switches the school to
active. That is the approval: nobody presses anything unless the match is
uncertain, and then the admin's "Confirm go-live" or a Telegram tap does it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from . import passes
from .models import EventKind, FoundingEvent, GoLive, GoLiveStatus, PioneerSettings
from .quote import current_tiers, tier_for


@dataclass(frozen=True)
class Imported:
    students: int
    fees_per_term: int


def imported_fees(school) -> Imported:
    """Active students and what their classes charge this term, in naira.

    Class fees only: a child's own adjustments (an opening balance, a discount)
    are left out, because the tier is about a term's fees, not old debts.
    Runs inside the school's own request, so the scoped managers apply.
    """
    from apps.students import fees
    from apps.students.models import Student, StudentStatus

    students = list(Student.all_objects.filter(branch__school=school, status=StudentStatus.ACTIVE))
    if not students:
        return Imported(0, 0)
    schedule = fees.load(students)
    total = Decimal("0")
    for student in students:
        position = schedule.position_for(student)
        total += max(position.expected - position.adjustment, Decimal("0"))
    return Imported(len(students), int(total))


def start(school, *, agreed: bool, collects_fees: str = "", biggest_problem: str = "") -> GoLive:
    """Called once, when a school starts setup. Importing is its first step, so
    the records import is switched on for it. The sign-up's answers about how it
    collects fees are kept here for the team."""
    from apps.schools.models import SchoolModule

    SchoolModule.set_state(school, "onboarding", True)
    go_live, _ = GoLive.objects.get_or_create(
        school=school,
        defaults={"collects_fees": collects_fees, "biggest_problem": (biggest_problem or "").strip()},
    )
    if agreed and go_live.agreed_at is None:
        go_live.agreed_at = timezone.now()
        go_live.save(update_fields=["agreed_at"])
    FoundingEvent.objects.create(kind=EventKind.SETUP_STARTED)
    return go_live


def note_import(school) -> None:
    """The first finished import, counted once per school."""
    go_live = GoLive.objects.filter(school=school, first_import_at__isnull=True).first()
    if go_live is None:
        return
    go_live.first_import_at = timezone.now()
    go_live.save(update_fields=["first_import_at"])
    FoundingEvent.objects.create(kind=EventKind.IMPORT_DONE)


def price(go_live: GoLive, now=None) -> GoLive:
    """Work out the price from what is imported now, while the school is in setup.

    The first time this runs is the school's first look at its price, which
    starts how long the price is good for (to the group's close date, or
    ``quote_valid_days``). An expired price gets a fresh validity at today's
    prices, like a refreshed quote.
    """
    from .services import price_valid_until

    if go_live.status != GoLiveStatus.SETUP:
        return go_live
    now = now or timezone.now()
    found = imported_fees(go_live.school)
    go_live.students = found.students
    go_live.fees_per_term = found.fees_per_term
    if (found.students and found.fees_per_term) or go_live.joined_before_passes:
        # A school from before passes may never have imported: the first tier.
        tier = tier_for(found.fees_per_term, current_tiers())
        go_live.tier, go_live.term_price = tier.number, tier.term_price
        if go_live.priced_at is None:
            go_live.priced_at = now
            FoundingEvent.objects.create(kind=EventKind.GO_LIVE_VIEWED)
        if go_live.price_valid_until is None or now > go_live.price_valid_until:
            go_live.price_valid_until = price_valid_until(now)
    go_live.save()
    return go_live


def make_live(go_live_id: int, note: str, alert=None) -> GoLive:
    """The go-live step. Paid: take a place and switch the school on.

    Full by the time the money arrives (the last place went to someone else
    first): the school stays in setup, is marked for a full refund, and you are
    told. Runs in one transaction with the place count, so two payments can't
    both take the last place.
    """
    from apps.schools.models import School, SchoolStatus

    from .places import places_left

    with transaction.atomic():
        PioneerSettings.objects.select_for_update().filter(pk=1).first()  # one place-taker at a time
        go_live = GoLive.objects.select_for_update().get(pk=go_live_id)
        if go_live.status in (GoLiveStatus.LIVE, GoLiveStatus.REFUNDED):
            return go_live
        renewing = go_live.status == GoLiveStatus.LAPSED
        now = timezone.now()
        go_live.paid_at = now if renewing else (go_live.paid_at or now)
        if alert is not None:
            alert.go_live = go_live
            alert.save(update_fields=["go_live"])
        settings = PioneerSettings.load()
        # A renewal already holds its place.
        # So does a school that was here before passes.
        if not renewing and not go_live.joined_before_passes and places_left(settings) <= 0:
            go_live.status = GoLiveStatus.NO_PLACE
            go_live.add_note(f"{note} No Founding School Cohort place left: refund due in full.")
            go_live.save()
            transaction.on_commit(lambda: _tell(go_live, alert, full=True))
            return go_live
        go_live.status = GoLiveStatus.LIVE
        go_live.live_at = now
        if not renewing:
            go_live.price_hold_terms = settings.price_hold_terms
            go_live.increase_cap_percent = settings.increase_cap_percent
        if go_live.founding_until is None:
            # The founding price runs to the end of its third term from now.
            go_live.founding_until = passes.term_ends(3, now, settings)
        go_live.add_note(note)
        go_live.save()
        # A pass runs from now; an older go-live with no pass has no end.
        paid_until = passes.ends_at(go_live.pass_kind, now, settings) if go_live.pass_kind else None
        School.all_objects.filter(pk=go_live.school_id).update(
            status=SchoolStatus.ACTIVE, paid_until=paid_until,
        )
        if not renewing:
            FoundingEvent.objects.create(kind=EventKind.DEPOSIT_PAID)
        transaction.on_commit(lambda: _tell(go_live, alert, full=False))
        return go_live


class PassError(ValueError):
    pass


#: Statuses a school can pick or change its pass in.
CAN_PICK = (GoLiveStatus.SETUP, GoLiveStatus.LAPSED)


def choose_pass(go_live: GoLive, kind: str, now=None) -> GoLive:
    """The owner picked a pass: that price is now the amount to transfer.

    Priced from the school's term price. A renewal's price window starts again,
    so a lapsed school's transfer is matched whenever it pays.
    """
    from .services import price_valid_until

    if kind not in passes.PassKind.values:
        raise PassError("Pick a week, a month, a term or three terms.")
    if go_live.status not in CAN_PICK:
        raise PassError("This school isn't waiting to go live.")
    if not go_live.term_price:
        raise PassError("Import your students and fees first.")
    now = now or timezone.now()
    go_live.pass_kind = kind
    go_live.full_price = passes.price_of(kind, go_live.term_price)
    go_live.amount_due = passes.price_of(kind, go_live.term_price, passes.discount_for(go_live, now))
    if go_live.status == GoLiveStatus.LAPSED:
        settings = PioneerSettings.load()
        go_live.priced_at = now
        go_live.price_valid_until = now + timedelta(days=settings.quote_valid_days)
    elif go_live.price_valid_until is None or now > go_live.price_valid_until:
        go_live.priced_at = go_live.priced_at or now
        go_live.price_valid_until = price_valid_until(now)
    go_live.save()
    return go_live


def lapse(school, now=None) -> bool:
    """The pass ran out: lock the school again, keeping its place and records.

    Called on the school's next request (``core.middleware.TenantMiddleware``),
    so no scheduled job is needed. Renewing is picking a pass again.
    """
    from apps.schools.models import School, SchoolStatus

    now = now or timezone.now()
    if not school.passes_on:
        return False  # free on purpose
    if school.status != SchoolStatus.ACTIVE or school.paid_until is None or now <= school.paid_until:
        return False
    with transaction.atomic():
        changed = School.all_objects.filter(
            pk=school.pk, status=SchoolStatus.ACTIVE, paid_until__lt=now,
        ).update(status=SchoolStatus.SETUP)
        if changed:
            GoLive.objects.filter(school_id=school.pk, status=GoLiveStatus.LIVE).update(
                status=GoLiveStatus.LAPSED,
            )
    school.status = SchoolStatus.SETUP
    return True


#: The statuses a school from before passes can be in and still be moved.
_OLDER_STATUSES = ("active", "trialing")


def older_free_until():
    """``PioneerSettings.older_schools_free_until``, cached: the middleware asks
    on every request. Saving the settings clears it."""
    from django.core.cache import cache

    from .models import OLDER_FREE_UNTIL_KEY

    found = cache.get(OLDER_FREE_UNTIL_KEY)
    if found is None:
        day = PioneerSettings.load().older_schools_free_until
        found = day.isoformat() if day else ""
        cache.set(OLDER_FREE_UNTIL_KEY, found, 300)
    return date.fromisoformat(found) if found else None


def free_until(school, settings=None):
    """The last free day of a school from before passes, or None.

    None when it has passes off (free on purpose), already has a go-live, or
    the platform left the date blank (older schools stay on their old plan).
    """
    if not school.passes_on or school.status not in _OLDER_STATUSES:
        return None
    # One that opened the checkout early still has its free time.
    if GoLive.objects.filter(school_id=school.pk).exclude(
        joined_before_passes=True, status=GoLiveStatus.SETUP,
    ).exists():
        return None
    return (settings or PioneerSettings.load()).older_schools_free_until


def go_live_for_checkout(school) -> GoLive:
    """The school's go-live, made now for one from before passes (or kept free)
    that wants to pay early. Its status is left alone: it is not locked."""
    go_live = GoLive.objects.filter(school_id=school.pk).first()
    if go_live is None:
        go_live, _ = GoLive.objects.get_or_create(
            school=school, defaults={"joined_before_passes": True, "first_import_at": timezone.now()},
        )
    return go_live


def move_onto_passes(school, now=None, *, now_please: bool = False) -> bool:
    """A school from before passes, past its free time: it picks a pass now.

    Gets a go-live of its own (it needs no founding place, and gets the founding
    price) and goes into setup, so it is locked like a new school until it pays.
    Called on the school's next request, like :func:`lapse`. ``now_please``
    skips the free time: the platform owner's "Start passes now".
    """
    from apps.schools.models import School, SchoolStatus

    now = now or timezone.now()
    if not now_please:
        # The cheap check first: most requests stop here, with no query.
        last_free_day = older_free_until()
        if last_free_day is None or timezone.localdate(now) <= last_free_day:
            return False
        if free_until(school) is None:
            return False
    if now_please and (not school.passes_on or school.status not in _OLDER_STATUSES):
        return False
    if not now_please and school.paid_until is not None and now <= school.paid_until:
        return False  # an older plan still paid for runs to its end
    with transaction.atomic():
        go_live, made = GoLive.objects.get_or_create(
            school=school,
            defaults={"joined_before_passes": True, "first_import_at": now},
        )
        # Made already if it opened the checkout early and never paid.
        if not made and not (go_live.joined_before_passes and go_live.status == GoLiveStatus.SETUP):
            return False
        go_live.add_note("Was on SchoolCord before passes: free time over, picks a pass now.", now)
        go_live.save(update_fields=["admin_note"])
        School.all_objects.filter(pk=school.pk).update(status=SchoolStatus.SETUP, paid_until=None)
    school.status, school.paid_until = SchoolStatus.SETUP, None
    return True


def set_passes(school, on: bool, now=None) -> None:
    """The platform's switch. Off: free on purpose, unlocked now. On: back to
    paying, locked now if it was waiting to pick a pass."""
    from apps.schools.models import School, SchoolStatus

    now = now or timezone.now()
    with transaction.atomic():
        status = school.status
        go_live = GoLive.objects.filter(school_id=school.pk).first()
        if not on and status == SchoolStatus.SETUP:
            status = SchoolStatus.ACTIVE
        elif on and status == SchoolStatus.ACTIVE and go_live is not None and go_live.status in CAN_PICK:
            status = SchoolStatus.SETUP
        School.all_objects.filter(pk=school.pk).update(passes_on=on, status=status)
        school.passes_on, school.status = on, status
    if on:
        lapse(school, now)  # a pass that ended while it was off


def undo_live(go_live_id: int, note: str) -> GoLive:
    """"Not theirs": the payment was someone else's. Back to setup, place freed."""
    from apps.schools.models import School, SchoolStatus

    with transaction.atomic():
        go_live = GoLive.objects.select_for_update().get(pk=go_live_id)
        go_live.status = GoLiveStatus.SETUP
        go_live.paid_at = go_live.live_at = None
        go_live.add_note(note)
        go_live.save()
        School.all_objects.filter(pk=go_live.school_id).update(status=SchoolStatus.SETUP)
        return go_live


def _tell(go_live: GoLive, alert, *, full: bool) -> None:
    from .notify import send_go_live, send_live_email

    send_go_live(go_live, alert, full=full)
    if not full:
        send_live_email(go_live)
