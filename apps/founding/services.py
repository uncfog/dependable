"""What happens when a school applies, kept out of the view so the admin and
tests can do the same."""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import quote as urlquote

from django.conf import settings as django_settings
from django.db import transaction
from django.utils import timezone

from . import config
from .models import PioneerApplication, PioneerSettings, PricingTier, Status
from .places import places_left
from .quote import quote


def apply_quote(application: PioneerApplication, now=None, settings: PioneerSettings | None = None) -> PioneerApplication:
    """Price ``application`` and set its validity. Does not save.

    With no places left it is priced but put on the waiting list, not asked to pay.
    """
    now = now or timezone.now()
    settings = settings or PioneerSettings.load()
    q = quote(application.number_of_students, application.average_fee_per_student)
    application.tier = q.tier.number
    application.term_price = q.price
    application.slot_fee = q.slot_fee
    application.quote_valid_until = price_valid_until(now, settings)
    application.price_lock = settings.price_lock_words
    full = places_left(settings) <= 0 or cohort_closed(now, settings)
    application.status = Status.WAITING if full else Status.QUOTED
    return application


def price_valid_until(now=None, settings: PioneerSettings | None = None):
    """How long a price shown now stays good: to the end of the day this group
    closes, or ``quote_valid_days`` from now if no close date is set."""
    from datetime import datetime, time

    now = now or timezone.now()
    settings = settings or PioneerSettings.load()
    if settings.cohort_closes_on:
        end = datetime.combine(settings.cohort_closes_on, time(23, 59, 59))
        return timezone.make_aware(end, timezone.get_current_timezone())
    return now + timedelta(days=settings.quote_valid_days)


def cohort_closed(now=None, settings: PioneerSettings | None = None) -> bool:
    """True once the close date has passed. No date set: never closed."""
    settings = settings or PioneerSettings.load()
    if not settings.cohort_closes_on:
        return False
    return timezone.localdate(now or timezone.now()) > settings.cohort_closes_on


def refresh_quote(application: PioneerApplication, now=None) -> bool:
    """Give an expired quote a fresh one, at today's prices. Returns whether it did."""
    if not application.quote_has_expired(now):
        return False
    apply_quote(application, now=now)
    application.add_note("Fresh quote requested by the applicant.")
    application.save()
    return True


def extend_quote(application: PioneerApplication, now=None) -> None:
    """Another full validity period from now, at the price already quoted."""
    now = now or timezone.now()
    application.quote_valid_until = price_valid_until(now)
    if application.status == Status.EXPIRED:
        application.status = Status.QUOTED


def expire_stale_quotes(now=None) -> int:
    """Mark quotes past their date as expired. Returns how many changed."""
    now = now or timezone.now()
    with transaction.atomic():
        return PioneerApplication.objects.filter(
            status=Status.QUOTED, quote_valid_until__lt=now,
        ).update(status=Status.EXPIRED)


def bank_details(settings: PioneerSettings | None = None) -> dict:
    """The account slot fees are paid into: Pioneer settings, then the BILLING_* settings."""
    s = settings or PioneerSettings.load()
    details = {
        "bank_name": s.bank_name or getattr(django_settings, "BILLING_BANK_NAME", ""),
        "account_number": s.account_number or getattr(django_settings, "BILLING_ACCOUNT_NUMBER", ""),
        "account_name": s.account_name or getattr(django_settings, "BILLING_ACCOUNT_NAME", ""),
    }
    details["complete"] = all(details.values())
    return details


def whatsapp(settings: PioneerSettings | None = None, text: str = "") -> dict:
    s = settings or PioneerSettings.load()
    number = "".join(c for c in (s.whatsapp_number or config.DEFAULT_WHATSAPP_NUMBER) if c.isdigit())
    local = "0" + number[3:] if number.startswith("234") and len(number) == 13 else number
    display = f"{local[:4]} {local[4:7]} {local[7:]}" if len(local) == 11 else local
    url = f"https://wa.me/{number}"
    if text:
        url += "?text=" + urlquote(text)
    return {"number": number, "display": display, "url": url}


def page_context(settings: PioneerSettings | None = None, price_lock: str = "") -> dict:
    """The values the founding templates show.

    ``price_lock`` is what one school was promised ("12 months"), for its own
    quote; left blank, today's setting is shown.
    """
    s = settings or PioneerSettings.load()
    price_lock = price_lock or s.price_lock_words
    perks = (
        "Free setup, done for you",
        "One feature vote every term",
        f"Your price held for {price_lock}, then increases capped at "
        f"{s.increase_cap_percent}% a year",
        "Founding school status",
    )
    wa = whatsapp(s)
    return {
        "founding": {
            "total_places": s.total_places,
            "places_left": places_left(s),
            "quote_days": s.quote_valid_days,
            "setup_fee": config.SETUP_FEE,
            "price_lock": price_lock,
            "cohort_closes_on": s.cohort_closes_on,
            "next_cohort_opens_on": s.next_cohort_opens_on,
            "self_service_open": s.self_service_open,
            "increase_cap": s.increase_cap_percent,
            "refund_line": config.REFUND_LINE,
            "why_limited": config.WHY_LIMITED_LINE,
            "no_vacation_charge": config.NO_VACATION_CHARGE_LINE,
            "perks": perks,
            "tiers": list(PricingTier.objects.order_by("fees_from")),
            "whatsapp_display": wa["display"],
            "whatsapp_url": wa["url"],
            "whatsapp_proof_url": whatsapp(s, config.WHATSAPP_PROOF_TEXT)["url"],
        },
        "bank": bank_details(s),
    }
