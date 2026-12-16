"""Telling one press of Record, sent twice, from two payments.

On a slow connection a person presses again, or the browser resends. The test is
the shape of the payment: the same person, the same child and the same details
within two minutes, which is far longer than a resend takes and rarer than a real
second payment. Voided rows do not count, because re-entering a voided payment is
how a mistake gets corrected.

The caller holds a row lock across the check and the write. Without it, two copies
arriving together on two workers would both find nothing and both write. The lock
is on the child or applicant the money is for, so nobody else's payment waits.

A fingerprint because there is no column to hold a submission key yet.

Below that is :func:`find_duplicate`, the check the record screen makes before it
saves: the same money already on SchoolCord by another route.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta

from django.db.models import Q, Value
from django.db.models.functions import Replace, Upper
from django.utils import timezone

WINDOW = timedelta(minutes=2)


def lock_row(model, pk) -> None:
    """Hold ``model``'s row ``pk`` until the surrounding transaction ends."""
    # order_by() clears the default ordering: Student's joins other tables, and
    # the lock should not reach them.
    list(
        model.all_objects.select_for_update().filter(pk=pk).order_by().values_list("pk")
    )


def recent_twin(queryset, *, recorded_by):
    """The newest non-void row in ``queryset`` this person just entered, or None.

    ``queryset`` is already narrowed to the same money; this adds who and when.
    """
    return (
        queryset.filter(
            recorded_by=recorded_by, created_at__gte=timezone.now() - WINDOW
        )
        .exclude(status="void")
        .order_by("-pk")
        .first()
    )


# ===========================================================================
# "This looks like a payment already on SchoolCord"
# ===========================================================================
#
# The two-minute guard above catches one press sent twice. This catches the same
# money entered twice by different routes: a parent reported it in the app, and the
# bursar then types it in from the bank alert; or two people at one school record the
# same transfer. It asks before saving, and a person decides.

#: How far apart two payment dates can be and still read as the same payment.
NEAR_DAYS = 3


def normalise_reference(value) -> str:
    """"ft-2612 0045 abc" and "FT26120045ABC" are the same bank reference."""
    return re.sub(r"[\s\-]+", "", str(value or "")).upper()


def _normalised(field: str):
    return Replace(Replace(Upper(field), Value(" "), Value("")), Value("-"), Value(""))


@dataclass(frozen=True)
class Match:
    """A payment already on record that looks like the one being entered."""

    payment: object | None          # a child's Payment, when there is one to show
    transaction: object             # the PaymentTransaction it belongs to
    reason: str                     # "reference" or "child"

    @property
    def is_pending(self) -> bool:
        return self.transaction.status == "pending"

    @property
    def is_parent_report(self) -> bool:
        return self.transaction.source == "parent"

    @property
    def can_confirm_instead(self) -> bool:
        """A parent's report still waiting: confirm it rather than add a second one."""
        return self.is_pending and self.is_parent_report and self.payment is not None

    @property
    def amount(self):
        return self.transaction.amount

    @property
    def date_paid(self):
        return self.transaction.date_paid

    @property
    def reference(self) -> str:
        return self.transaction.reference

    @property
    def status_label(self) -> str:
        if self.is_pending:
            return "Waiting to be checked"
        return self.transaction.get_status_display()

    @property
    def children_label(self) -> str:
        from .models import Payment

        names = [
            p.student.full_name
            for p in Payment.all_objects.filter(transaction=self.transaction)
            .exclude(status="void").select_related("student")
        ]
        return ", ".join(names) or "Not yet shared"


def find_duplicate(*, school_id, students, amount, date_paid, reference="",
                   exclude_transaction_ids=()) -> Match | None:
    """The payment this one looks like, or ``None``.

    Among the school's payments that are not voided, pending or confirmed, from
    any source including parents' reports, it looks for:

    * the same bank reference, ignoring case, spaces and dashes; or
    * for one child, the same child and amount, paid within three days.

    One function, so the record screen asks it before showing the confirm step and
    again before saving, and the two can never disagree.
    """
    from .models import Payment, PaymentStatus, PaymentTransaction

    live = ~Q(status=PaymentStatus.VOID)
    wanted = normalise_reference(reference)
    if wanted:
        txn = (
            PaymentTransaction.all_objects.filter(live, school_id=school_id)
            .exclude(pk__in=list(exclude_transaction_ids))
            .annotate(norm=_normalised("reference"))
            .filter(norm=wanted)
            .order_by("-date_paid", "-pk")
            .first()
        )
        if txn is not None:
            payment = (
                Payment.all_objects.filter(transaction=txn).exclude(status=PaymentStatus.VOID)
                .select_related("student__school_class").order_by("pk").first()
            )
            return Match(payment=payment, transaction=txn, reason="reference")

    students = list(students)
    if len(students) == 1 and amount and date_paid:
        payment = (
            Payment.all_objects.filter(
                live,
                school_id=school_id,
                student=students[0],
                amount=amount,
                date_paid__gte=date_paid - timedelta(days=NEAR_DAYS),
                date_paid__lte=date_paid + timedelta(days=NEAR_DAYS),
            )
            .exclude(transaction_id__in=list(exclude_transaction_ids))
            .select_related("transaction", "student__school_class")
            .order_by("-date_paid", "-pk")
            .first()
        )
        if payment is not None and payment.transaction is not None:
            return Match(payment=payment, transaction=payment.transaction, reason="child")
    return None
