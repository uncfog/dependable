"""The passes a school can pay to go live: a week, a month, a term or three terms.

Every pass is priced from the school's own term price (its tier), as the pricing
spec sets it: a week is a sixth of a term, a month 40%, three terms 2⅔ terms.
Prices are rounded to the nearest ₦100, so the transfer is a round sum the
bank-alert reader can match exactly.

A week and a month run 7 and 30 days. A Term pass runs to the end of the term
the school is in (or the next one, bought in a holiday), and Three terms to the
end of the third, by the term end dates in Pioneer settings (the Lagos State
calendar by default).

Founding Schools pay the founding price, ``founding_discount_percent`` off
every pass, until the end of their third term after first going live
(``GoLive.founding_until``).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
from dataclasses import dataclass
from fractions import Fraction

from django.utils import timezone

from .models import PassKind

LAGOS = dt.timezone(dt.timedelta(hours=1))

#: Share of the term price.
_SHARE = {
    PassKind.WEEK: Fraction(1, 6),
    PassKind.MONTH: Fraction(2, 5),
    PassKind.TERM: Fraction(1),
    PassKind.THREE_TERMS: Fraction(8, 3),
}
#: Fixed lengths; the term passes follow the calendar instead.
_DAYS = {PassKind.WEEK: 7, PassKind.MONTH: 30}
#: How many term ends a calendar pass runs through.
_TERMS = {PassKind.TERM: 1, PassKind.THREE_TERMS: 3}


@dataclass(frozen=True)
class Pass:
    kind: str
    label: str
    full_price: int
    price: int
    until: dt.datetime

    #: Weeks from now to the end of the pass; set by ``passes_for``.
    weeks: float = 1.0
    #: How much less a week costs than on the Week pass, in percent (0: no saving).
    save_percent: int = 0

    @property
    def discounted(self) -> bool:
        return self.price < self.full_price

    @property
    def per_week(self) -> int:
        """The price per week, to the nearest ₦10, for comparing passes."""
        return int(round(self.price / max(self.weeks, 1) / 10)) * 10

    @property
    def title(self) -> str:
        return {"week": "1 Week", "month": "1 Month", "term": "1 Term", "three_terms": "3 Terms"}[self.kind]


def _round(value) -> int:
    return int(round(Fraction(value) / 100)) * 100


def price_of(kind: str, term_price: int, discount_percent: int = 0) -> int:
    """The pass's price, rounded to ₦100, after any founding discount."""
    full = _round(_SHARE[kind] * term_price)
    if not discount_percent:
        return full
    return _round(Fraction(full) * (100 - discount_percent) / 100)


def term_ends(count: int, now=None, settings=None) -> dt.datetime:
    """The end of the ``count``-th term end from now: end of that day in Lagos.

    The three dates in Pioneer settings repeat every year, so a date left from
    an old session still gives the right month and day.
    """
    from .models import PioneerSettings

    settings = settings or PioneerSettings.load()
    today = timezone.localtime(now or timezone.now(), LAGOS).date()
    stored = [settings.first_term_ends_on, settings.second_term_ends_on, settings.third_term_ends_on]
    ends = sorted({
        _same_day(day, day.year + shift)
        for day in stored
        for shift in range(today.year - day.year - 1, today.year - day.year + 4)
    })
    upcoming = [day for day in ends if day >= today]
    last = upcoming[count - 1]
    return dt.datetime.combine(last, dt.time(23, 59, 59), tzinfo=LAGOS)


def _same_day(day: dt.date, year: int) -> dt.date:
    try:
        return day.replace(year=year)
    except ValueError:  # 29 February
        return day.replace(year=year, day=28)


def ends_at(kind: str, now=None, settings=None) -> dt.datetime:
    now = now or timezone.now()
    if kind in _DAYS:
        return now + dt.timedelta(days=_DAYS[kind])
    return term_ends(_TERMS[kind], now, settings)


def discount_for(go_live, now=None, settings=None) -> int:
    """The founding discount this school gets on a pass bought now, in percent.

    Before it first goes live, and until the end of its third term after that.
    """
    from .models import PioneerSettings

    settings = settings or PioneerSettings.load()
    now = now or timezone.now()
    if go_live.founding_until is not None and now > go_live.founding_until:
        return 0
    return settings.founding_discount_percent


def passes_for(term_price: int | None, go_live=None, now=None) -> list[Pass]:
    """The four passes at this term price, shortest first. None priced: none."""
    from .models import PioneerSettings

    if not term_price:
        return []
    settings = PioneerSettings.load()
    now = now or timezone.now()
    discount = discount_for(go_live, now, settings) if go_live is not None else 0
    found = []
    for kind in _SHARE:
        until = ends_at(kind, now, settings)
        found.append(Pass(
            kind, PassKind(kind).label,
            price_of(kind, term_price), price_of(kind, term_price, discount), until,
            weeks=max((until - now).total_seconds() / (7 * 86400), 1.0),
        ))
    # Savings against the Week pass's weekly price. Late in a term a Term pass
    # can cost more a week than a Week pass: then it shows no saving.
    weekly = found[0].per_week
    return [
        dataclasses.replace(p, save_percent=max(0, round(100 - 100 * p.per_week / weekly)) if i else 0)
        for i, p in enumerate(found)
    ]
