"""The go-live lock on parents' payments.

A school that is still setting up can already be paid: parents send money
straight to the school's own bank account and report it in the parent app, and
each parent gets a receipt saying the school will confirm it. The school's staff
see only how many reports wait and their total. Who paid, and for which child,
shows once the school goes live. Nothing is lost: the reports are ordinary
pending payments, hidden by ``LockedPaymentManager`` until then.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from django.db.models import Count, Sum

from apps.core.tenancy import get_current_context


@dataclass(frozen=True)
class Waiting:
    count: int
    total: Decimal

    @property
    def label(self) -> str:
        return f"{self.count} parent payment{'' if self.count == 1 else 's'}"


def is_locked(request=None) -> bool:
    """The signed-in staff member's school has not gone live yet."""
    context = getattr(request, "tenant", None) if request is not None else None
    context = context or get_current_context()
    return bool(context and context.hide_parent_payments)


def waiting(request=None) -> Waiting:
    """Parents' reports the caller may count but not open, at their campuses."""
    from .models import Payment, PaymentSource, PaymentStatus

    context = getattr(request, "tenant", None) if request is not None else None
    context = context or get_current_context()
    if context is None or not context.is_authenticated:
        return Waiting(count=0, total=Decimal("0"))
    row = (
        Payment.all_objects.for_context(context)
        .filter(source=PaymentSource.PARENT, status=PaymentStatus.PENDING)
        .aggregate(count=Count("id"), total=Sum("amount"))
    )
    return Waiting(count=row["count"] or 0, total=row["total"] or Decimal("0"))
