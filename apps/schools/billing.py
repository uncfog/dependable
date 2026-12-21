"""Confirming a plan payment: the one place a school's plan changes.

Used by the platform owner's Plans & billing screen and by the Django admin action,
so both do exactly the same thing.

Two rules keep a school from paying less than the plan costs:

* Confirming needs the amount that actually arrived in the bank. Less than the
  order is due, and nothing changes.
* An order holds its price for ``PLAN_ORDER_VALID_DAYS``. An order that was not
  reported as paid within that window has expired: the checkout replaces it with
  a new order at today's price, it cannot be reported any more, and confirming it
  late needs today's price if that is higher than the price it was placed at.
"""

from __future__ import annotations

from datetime import timedelta
from enum import Enum

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import PlanOrder, SchoolStatus

OPEN_STATUSES = (
    PlanOrder.Status.AWAITING_TRANSFER,
    PlanOrder.Status.TRANSFER_REPORTED,
)


def valid_for() -> timedelta:
    return timedelta(days=settings.PLAN_ORDER_VALID_DAYS)


def expires_at(order: PlanOrder):
    return order.created_at + valid_for()


def is_expired(order: PlanOrder, now=None) -> bool:
    """An unpaid order nobody reported in time. A transfer reported before the
    deadline keeps the order's price, however long the money takes to arrive."""
    now = now or timezone.now()
    if order.status == PlanOrder.Status.AWAITING_TRANSFER:
        return now > expires_at(order)
    if order.status == PlanOrder.Status.TRANSFER_REPORTED:
        reported = order.transfer_reported_at or now
        return reported > expires_at(order)
    return False


def amount_due(order: PlanOrder, now=None) -> int:
    """What must have arrived before the order can be confirmed.

    The price the order was placed at, unless the order expired and the plan
    costs more today.
    """
    if not is_expired(order, now):
        return order.amount_naira
    from .plans import offer_for

    offer = offer_for(order.plan)
    current = offer.price_naira if offer and offer.price_naira else 0
    return max(order.amount_naira, current)


class ConfirmResult(Enum):
    CONFIRMED = "confirmed"
    NOT_OPEN = "not_open"  # already paid or cancelled
    NO_AMOUNT = "no_amount"  # nobody said what arrived
    SHORT = "short"  # less arrived than is due


def confirm_order(order: PlanOrder, amount_received: int | None) -> ConfirmResult:
    """Mark the transfer received and move the school onto the plan it paid for.

    ``amount_received`` is the naira that arrived in the bank for this reference.
    Changes nothing unless the order is open and that covers :func:`amount_due`.
    """
    with transaction.atomic():
        order = PlanOrder.all_objects.select_for_update().select_related("school").get(
            pk=order.pk
        )
        if order.status not in OPEN_STATUSES:
            return ConfirmResult.NOT_OPEN
        if amount_received is None:
            return ConfirmResult.NO_AMOUNT
        if amount_received < amount_due(order):
            return ConfirmResult.SHORT
        school = order.school
        school.plan = order.plan
        school.status = SchoolStatus.ACTIVE
        school.save(update_fields=["plan", "status", "updated_at"])
        order.status = PlanOrder.Status.PAID
        order.paid_at = timezone.now()
        order.amount_received_naira = amount_received
        order.save(update_fields=["status", "paid_at", "amount_received_naira", "updated_at"])
    return ConfirmResult.CONFIRMED
