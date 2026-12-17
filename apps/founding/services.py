"""What happens when a school applies, kept out of the view so the admin and
tests can do the same."""

from __future__ import annotations

from django.utils import timezone

from . import config
from .models import FoundingApplication, Status
from .quote import quote


def apply_quote(application: FoundingApplication, now=None) -> FoundingApplication:
    """Price ``application``, set its expiry and mark it quoted. Does not save."""
    now = now or timezone.now()
    q = quote(application.students, application.average_fee)
    application.tier = q.tier.number
    application.quote_price = q.price
    application.quote_slot_fee = q.slot_fee
    application.quote_expires_at = now + config.QUOTE_VALIDITY
    application.status = Status.QUOTED
    return application


def bank_details() -> dict:
    """The account slot fees are paid into: config first, then the BILLING_* settings."""
    from django.conf import settings

    details = {
        "bank_name": config.BANK_NAME or getattr(settings, "BILLING_BANK_NAME", ""),
        "account_number": config.ACCOUNT_NUMBER or getattr(settings, "BILLING_ACCOUNT_NUMBER", ""),
        "account_name": config.ACCOUNT_NAME or getattr(settings, "BILLING_ACCOUNT_NAME", ""),
    }
    details["complete"] = all(details.values())
    return details


def page_context() -> dict:
    """The config values the founding templates show."""
    return {
        "founding": {
            "total_places": config.TOTAL_PLACES,
            "quote_days": config.QUOTE_VALIDITY.days,
            "setup_fee": config.SETUP_FEE,
            "price_hold_months": config.PRICE_HOLD_MONTHS,
            "increase_cap": config.PRICE_INCREASE_CAP_PERCENT,
            "refund_line": config.REFUND_LINE,
            "why_limited": config.WHY_LIMITED_LINE,
            "no_vacation_charge": config.NO_VACATION_CHARGE_LINE,
            "perks": config.FOUNDING_PERKS,
            "tiers": config.TIERS,
            "whatsapp_display": config.WHATSAPP_DISPLAY,
            "whatsapp_url": config.WHATSAPP_URL,
        },
        "bank": bank_details(),
    }
