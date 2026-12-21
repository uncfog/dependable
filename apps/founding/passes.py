"""The passes a school can pay to go live: a week, a month, a term or three terms.

Every pass is priced from the school's own term price (its tier), as the
pricing spec sets it: a week is a sixth of a term, a month 40%, three terms 2⅔
terms. Prices are rounded to the nearest ₦100, so the transfer is a round sum
the bank-alert reader can match exactly.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from fractions import Fraction

from .models import PassKind

#: Share of the term price, and how long the pass lasts.
_RULES = {
    PassKind.WEEK: (Fraction(1, 6), timedelta(days=7)),
    PassKind.MONTH: (Fraction(2, 5), timedelta(days=30)),
    PassKind.TERM: (Fraction(1), timedelta(days=122)),
    PassKind.THREE_TERMS: (Fraction(8, 3), timedelta(days=365)),
}


@dataclass(frozen=True)
class Pass:
    kind: str
    label: str
    price: int
    length: timedelta

    @property
    def days(self) -> int:
        return self.length.days


def price_of(kind: str, term_price: int) -> int:
    share, _ = _RULES[kind]
    return int(round(share * term_price / 100)) * 100


def length_of(kind: str) -> timedelta:
    return _RULES[kind][1]


def passes_for(term_price: int | None) -> list[Pass]:
    """The four passes at this term price, shortest first. None priced: none."""
    if not term_price:
        return []
    return [
        Pass(kind, PassKind(kind).label, price_of(kind, term_price), length_of(kind))
        for kind in _RULES
    ]
