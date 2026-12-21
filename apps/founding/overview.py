"""What the platform owner's Plans & billing screen shows about going live.

The price list (every tier's four passes, at the founding and the full price),
the founding offer (discount, places, term end dates), payments that need a
person, and where each school stands. Read-only: prices and settings are
changed in the admin (Pricing tiers, Pioneer settings).
"""

from __future__ import annotations

from dataclasses import dataclass

from django.utils import timezone

from apps.schools.models import School

from . import passes
from .models import AlertStatus, BankAlert, GoLive, GoLiveStatus, PassKind, PioneerSettings, PricingTier
from .places import places_left, places_taken
from .services import bank_details

#: The passes in the order the price list shows them.
KINDS = (PassKind.WEEK, PassKind.MONTH, PassKind.TERM, PassKind.THREE_TERMS)
TITLES = {PassKind.WEEK: "1 Week", PassKind.MONTH: "1 Month", PassKind.TERM: "1 Term", PassKind.THREE_TERMS: "3 Terms"}


@dataclass(frozen=True)
class PriceCell:
    full: int
    founding: int


@dataclass(frozen=True)
class PriceRow:
    tier: PricingTier
    cells: list[PriceCell]


def price_rows(discount: int) -> list[PriceRow]:
    return [
        PriceRow(tier, [
            PriceCell(passes.price_of(kind, tier.term_price), passes.price_of(kind, tier.term_price, discount))
            for kind in KINDS
        ])
        for tier in PricingTier.objects.order_by("fees_from")
    ]


def to_check() -> dict:
    """Payments that need a person: near matches, and schools owed a refund."""
    return {
        "near": list(
            BankAlert.objects.filter(status=AlertStatus.NEAR).order_by("-occurred_at", "-pk")[:20]
        ),
        "waiting": list(
            GoLive.objects.select_related("school").filter(status=GoLiveStatus.WAITING).order_by("created_at")
        ),
        "refunds": list(
            GoLive.objects.select_related("school").filter(status=GoLiveStatus.NO_PLACE).order_by("created_at")
        ),
    }


def context(now=None) -> dict:
    now = now or timezone.now()
    settings = PioneerSettings.load()
    discount = settings.founding_discount_percent
    go_lives = list(GoLive.objects.select_related("school").order_by("school__name"))
    return {
        "founding": {
            "discount": discount,
            "places_left": places_left(settings),
            "places_taken": places_taken(),
            "total_places": settings.total_places,
            "term_ends": [passes.term_ends(n, now, settings) for n in (1, 2, 3)],
            "bank_ready": bank_details(settings)["complete"],
            "pass_titles": [TITLES[k] for k in KINDS],
            "price_rows": price_rows(discount),
            "to_check": to_check(),
            "go_lives": go_lives,
            "live_count": sum(1 for g in go_lives if g.status == GoLiveStatus.LIVE),
            "setup_count": sum(1 for g in go_lives if g.status in (GoLiveStatus.SETUP, GoLiveStatus.LAPSED)),
            # Schools from before passes: no go-live, so nothing locks them.
            "older_free_until": settings.older_schools_free_until,
            "older_schools": list(School.all_objects.filter(go_live__isnull=True).order_by("name")),
        },
    }
