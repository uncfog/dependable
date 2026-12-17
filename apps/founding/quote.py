"""The instant quote: which tier a school is in, and what it pays.

Pure: no database, no settings, no clock. Everything it knows is in ``config``.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import config
from .config import Tier


@dataclass(frozen=True)
class Quote:
    tier: Tier
    #: Students x average term fee, in naira.
    fees_per_term: int

    @property
    def price(self) -> int:
        return self.tier.price

    @property
    def slot_fee(self) -> int:
        return self.tier.slot_fee

    @property
    def first_term_balance(self) -> int:
        """The first term's price, less the slot fee already paid."""
        return self.tier.price - self.tier.slot_fee


def tier_for_fees(fees_per_term: int) -> Tier:
    """The tier for a school collecting ``fees_per_term`` naira a term."""
    if fees_per_term < 0:
        raise ValueError("Fees collected can't be negative.")
    if fees_per_term < config.TIER_1_BELOW:
        number = 1
    elif fees_per_term <= config.TIER_2_UP_TO:
        number = 2
    elif fees_per_term <= config.TIER_3_UP_TO:
        number = 3
    elif fees_per_term <= config.TIER_4_UP_TO:
        number = 4
    else:
        number = 5
    return next(tier for tier in config.TIERS if tier.number == number)


def quote(students: int, average_fee: int) -> Quote:
    """Tier, price and slot fee for ``students`` paying ``average_fee`` naira a term."""
    if students < 0 or average_fee < 0:
        raise ValueError("Students and fees can't be negative.")
    fees = int(students) * int(average_fee)
    return Quote(tier=tier_for_fees(fees), fees_per_term=fees)
