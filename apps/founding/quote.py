"""The instant quote: which tier a school is in, and what it pays.

``tier_for`` is the one place the tier is decided. It is pure: give it the fees
and the tier rows and it needs no database, settings or clock. ``quote`` reads
the rows from the database (the admin's Pricing tiers) unless handed them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Protocol


class TierLike(Protocol):
    number: int
    label: str
    fees_from: int
    term_price: int
    slot_fee: int


@dataclass(frozen=True)
class Tier:
    number: int
    label: str
    fees_from: int
    term_price: int
    slot_fee: int


def tier_for(fees_per_term: int, tiers: Iterable[TierLike]) -> TierLike:
    """The tier for a school collecting ``fees_per_term`` naira a term.

    The tier whose ``fees_from`` is the highest at or below the fees. The lowest
    tier must start at 0, so every school lands somewhere.
    """
    if fees_per_term < 0:
        raise ValueError("Fees collected can't be negative.")
    rows = sorted(tiers, key=lambda t: t.fees_from)
    if not rows:
        raise ValueError("No pricing tiers are set up.")
    if rows[0].fees_from != 0:
        raise ValueError("The lowest pricing tier must start at ₦0.")
    chosen = rows[0]
    for row in rows:
        if row.fees_from <= fees_per_term:
            chosen = row
        else:
            break
    return chosen


@dataclass(frozen=True)
class Quote:
    tier: TierLike
    #: Students x average term fee, in naira.
    fees_per_term: int

    @property
    def price(self) -> int:
        return self.tier.term_price

    @property
    def slot_fee(self) -> int:
        return self.tier.slot_fee

    @property
    def first_term_balance(self) -> int:
        """The first term's price, less the slot fee already paid."""
        return self.tier.term_price - self.tier.slot_fee


def current_tiers() -> list[TierLike]:
    from .models import PricingTier

    return list(PricingTier.objects.order_by("fees_from"))


def quote(students: int, average_fee: int, tiers: Iterable[TierLike] | None = None) -> Quote:
    """Tier, price and slot fee for ``students`` paying ``average_fee`` naira a term."""
    if students < 0 or average_fee < 0:
        raise ValueError("Students and fees can't be negative.")
    fees = int(students) * int(average_fee)
    return Quote(tier=tier_for(fees, current_tiers() if tiers is None else tiers), fees_per_term=fees)
