"""Sharing one sum of money across children. The only way to change shared money.

Every change takes a row lock on the transaction first, so two people sharing out the
same money at the same moment queue up, and the second sees what the first left. That
lock is what makes the rule true: **allocations can never exceed the amount received.**

Three decisions the school owner made, all enforced here:

* paying a child more than they owe needs explicit confirmation, and otherwise the
  money stays unallocated;
* credit moves between siblings only by a logged void and a new allocation, which is
  :func:`reallocate`, and never by itself;
* staff at a campus allocate only to children there, and a school owner across them.

Money that belongs to one child is corrected as ever, through its ``Payment``.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.core.roles import Scope, scope_for
from apps.core.tenancy import TenantContext
from apps.families.models import FamilyMembership
from apps.fees.models import Term
from apps.students import fees

from .models import (
    Payment,
    PaymentLabel,
    PaymentSource,
    PaymentStatus,
    PaymentTransaction,
    TransactionKind,
)

ZERO = Decimal("0")


class AllocationError(Exception):
    """Refused. The message is written for the person at the screen."""


class ExceedsReceived(AllocationError):
    def __init__(self, unallocated: Decimal):
        self.unallocated = unallocated
        super().__init__(f"Only {unallocated:,.2f} of this payment is left to allocate.")


class WouldOverpay(AllocationError):
    """Asked for more than the child owes, with no confirmation that it is meant."""

    def __init__(self, owed: Decimal, amount: Decimal):
        self.owed = owed
        self.amount = amount
        super().__init__(
            f"That is more than this child owes ({owed:,.2f}). Confirm it to keep the "
            f"difference as their credit, or leave it unallocated."
        )


class NotInFamily(AllocationError):
    def __init__(self):
        super().__init__("That child is not in the family this payment came from.")


class CampusNotAllowed(AllocationError):
    def __init__(self):
        super().__init__("That child is at another campus. Ask the school owner to do this.")


def may_allocate_to(actor, student) -> bool:
    """The campus rule. School-wide and platform accounts may reach any campus."""
    scope = scope_for(TenantContext.from_user(actor).role)
    if scope is not Scope.BRANCH:
        return True
    return actor.branch_id == student.branch_id


def receive(*, amount, date_paid, method, actor=None, branch, family=None, reference="",
            payer_name="", note="", status=PaymentStatus.CONFIRMED,
            source=PaymentSource.MANUAL, receipt=None, legacy_reference="",
            legacy_receipt_number="", confirmed_at=None) -> PaymentTransaction:
    """Record money that came in, ready to be shared out."""
    if amount <= ZERO:
        raise AllocationError("A payment has to be more than nothing.")
    now = timezone.now()
    confirmed = status == PaymentStatus.CONFIRMED
    return PaymentTransaction.all_objects.create(
        school_id=branch.school_id,
        branch=branch,
        kind=TransactionKind.FAMILY,
        family=family,
        amount=amount,
        date_paid=date_paid,
        method=method,
        reference=reference,
        payer_name=payer_name,
        note=note,
        receipt=receipt or "",
        source=source,
        status=status,
        recorded_by=actor,
        confirmed_by=actor if confirmed else None,
        confirmed_at=(confirmed_at or now) if confirmed else None,
        legacy_reference=legacy_reference,
        legacy_receipt_number=legacy_receipt_number,
    )


def receive_for_one_child(student, term, *, amount, date_paid, method, actor=None, reference="",
                          payer_name="", status=PaymentStatus.CONFIRMED,
                          source=PaymentSource.MANUAL, legacy_reference="",
                          legacy_receipt_number="", confirmed_at=None) -> PaymentTransaction:
    """A past payment for one child, keeping when it was actually confirmed."""
    confirmed = status == PaymentStatus.CONFIRMED
    stamp = (confirmed_at or timezone.now()) if confirmed else None
    txn = PaymentTransaction.all_objects.create(
        school_id=student.school_id,
        branch_id=student.branch_id,
        kind=TransactionKind.INDIVIDUAL,
        amount=amount,
        date_paid=date_paid,
        method=method,
        reference=reference,
        payer_name=payer_name,
        source=source,
        status=status,
        recorded_by=actor,
        confirmed_by=actor if confirmed else None,
        confirmed_at=stamp,
        legacy_reference=legacy_reference,
        legacy_receipt_number=legacy_receipt_number,
    )
    Payment(
        school_id=student.school_id,
        branch_id=student.branch_id,
        transaction=txn,
        student=student,
        term=term,
        amount=amount,
        date_paid=date_paid,
        method=method,
        reference=reference,
        source=source,
        status=status,
        recorded_by=actor,
        confirmed_by=actor if confirmed else None,
        confirmed_at=stamp,
    ).save()
    return txn


def _locked(txn: PaymentTransaction) -> PaymentTransaction:
    return PaymentTransaction.all_objects.select_for_update().get(pk=txn.pk)


@transaction.atomic
def allocate(txn: PaymentTransaction, student, amount, *, actor=None,
             label=PaymentLabel.SCHOOL_FEES, note="", allow_credit=False, term=None) -> Payment:
    """Give ``student`` a share, credited to ``term`` or else their campus's current one."""
    txn = _locked(txn)
    amount = Decimal(amount)

    if not txn.is_shared:
        raise AllocationError("This payment is for one child, so it can't be shared.")
    if txn.status == PaymentStatus.VOID:
        raise AllocationError("This payment has been voided.")
    if amount <= ZERO:
        raise AllocationError("An allocation has to be more than nothing.")
    if student.school_id != txn.school_id:
        raise AllocationError("That child is at a different school.")
    if actor is not None and not may_allocate_to(actor, student):
        raise CampusNotAllowed()
    if txn.family_id and not FamilyMembership.all_objects.filter(
        family_id=txn.family_id, student=student, ended_at__isnull=True
    ).exists():
        raise NotInFamily()

    left = txn.unallocated
    if amount > left:
        raise ExceedsReceived(left)

    term = term or Term.all_objects.filter(branch_id=student.branch_id, is_current=True).first()
    if term is None:
        raise AllocationError(
            f"{student.branch.name} has no current term to credit this payment to."
        )

    if not allow_credit:
        # Money on its way to this child counts, or a second share could overpay them.
        pending = sum(
            Payment.all_objects.filter(
                student=student, status=PaymentStatus.PENDING
            ).values_list("amount", flat=True),
            ZERO,
        )
        owed = max(fees.position_for(student).total_owed - pending, ZERO)
        if amount > owed:
            raise WouldOverpay(owed, amount)

    payment = Payment(
        school_id=student.school_id,
        branch_id=student.branch_id,
        transaction=txn,
        student=student,
        term=term,
        amount=amount,
        date_paid=txn.date_paid,
        label=label,
        method=txn.method,
        reference=txn.reference,
        source=txn.source,
        status=txn.status,
        note=note,
        recorded_by=actor,
    )
    if txn.status == PaymentStatus.CONFIRMED:
        payment.confirmed_by = actor
        if txn.source == PaymentSource.IMPORT:
            payment.confirmed_at = txn.confirmed_at
    payment.save()
    return payment


@transaction.atomic
def confirm(txn: PaymentTransaction, *, actor=None) -> PaymentTransaction:
    """Accept pending money. Its shares start counting in the same moment."""
    txn = _locked(txn)
    if txn.status == PaymentStatus.VOID:
        raise AllocationError("This payment has been voided.")
    if txn.status == PaymentStatus.CONFIRMED:
        return txn
    for payment in txn.shares().filter(status=PaymentStatus.PENDING):
        payment.confirm(by=actor)
    txn.status = PaymentStatus.CONFIRMED
    txn.confirmed_by = actor
    txn.confirmed_at = timezone.now()
    txn.save()
    return txn


def _reason(reason: str) -> str:
    reason = (reason or "").strip()
    if not reason:
        raise AllocationError("Say why, so the record explains itself later.")
    return reason


@transaction.atomic
def void_allocation(payment: Payment, *, actor=None, reason: str) -> Payment:
    """Take back one child's share. The money returns to unallocated."""
    reason = _reason(reason)
    if payment.transaction_id:
        _locked(payment.transaction)
    payment = Payment.all_objects.get(pk=payment.pk)
    if payment.status == PaymentStatus.VOID:
        return payment
    return payment.void(by=actor, reason=reason)


@transaction.atomic
def reallocate(payment: Payment, to_student, *, actor=None, reason: str,
               allow_credit=False) -> Payment:
    """Move a share to another child: a logged void and a new allocation, or neither."""
    amount = payment.amount
    txn = payment.transaction
    label = payment.label
    void_allocation(payment, actor=actor, reason=reason)
    return allocate(
        txn, to_student, amount, actor=actor, label=label,
        note=f"Moved from {payment.receipt_number}.", allow_credit=allow_credit,
    )


@transaction.atomic
def void_transaction(txn: PaymentTransaction, *, actor=None, reason: str) -> PaymentTransaction:
    """The whole sum was wrong, such as a bounced cheque. Every share goes with it."""
    reason = _reason(reason)
    txn = _locked(txn)
    if txn.status == PaymentStatus.VOID:
        return txn
    for payment in txn.shares().exclude(status=PaymentStatus.VOID):
        payment.void(by=actor, reason=reason)
    txn.status = PaymentStatus.VOID
    txn.voided_by = actor
    txn.voided_at = timezone.now()
    txn.void_reason = reason[:250]
    txn.save()
    return txn


# ===========================================================================
# Sharing a family payment as it is recorded
# ===========================================================================

#: How a family payment is shared between the ticked children.
SPLIT_OLDEST = "oldest"
SPLIT_EQUAL = "equal"
SPLIT_CUSTOM = "custom"
#: Each child's share in proportion to what they owe: what the parent app does, and so
#: the record screen's default.
SPLIT_PROPORTIONAL = "proportional"
SPLIT_MODES = (
    (SPLIT_OLDEST, "Oldest first"),
    (SPLIT_EQUAL, "Equally"),
    (SPLIT_CUSTOM, "Custom"),
)
#: The record screen's "Share it" choice, default first.
RECORD_SPLIT_MODES = (
    (SPLIT_PROPORTIONAL, "In proportion"),
    (SPLIT_OLDEST, "Oldest debt first"),
    (SPLIT_EQUAL, "Equally"),
    (SPLIT_CUSTOM, "Custom"),
)
KOBO = Decimal("0.01")


class SplitError(AllocationError):
    """A split that cannot be made as asked. The message is for the person."""


@dataclass(frozen=True)
class SplitChild:
    """One child a family payment could be shared to, and how much they can take.

    ``owed`` is what :func:`allocate` will accept for them right now: everything they
    owe, less money already on its way to them in pending payments. ``oldest`` is the
    sort key of the earliest term they still owe for, or ``None`` if they owe nothing.
    """

    student: object
    owed: Decimal
    oldest: tuple | None = None
    oldest_label: str = ""


def children_for_split(family, actor=None) -> list[SplitChild]:
    """The family's active children the caller may share money to, with what each owes."""
    from apps.students.models import Student, StudentStatus

    ids = FamilyMembership.objects.filter(
        family=family, ended_at__isnull=True
    ).values_list("student_id", flat=True)
    students = [
        s for s in Student.objects.filter(pk__in=list(ids), status=StudentStatus.ACTIVE)
        .select_related("school_class", "branch").order_by("last_name", "first_name")
        if actor is None or may_allocate_to(actor, s)
    ]
    return split_children(students)


def split_children(students) -> list[SplitChild]:
    """What each of ``students`` can take, in the order given.

    Any children, family or not: the record screen shares one payment between
    whichever children the school picks.
    """
    students = list(students)
    if not students:
        return []
    schedule = fees.load(students)
    pending: dict[int, Decimal] = {}
    for row in Payment.all_objects.filter(
        student_id__in=[s.pk for s in students], status=PaymentStatus.PENDING
    ).values("student_id", "amount"):
        pending[row["student_id"]] = pending.get(row["student_id"], ZERO) + row["amount"]
    children = []
    for student in students:
        owed = max(
            schedule.position_for(student).total_owed - pending.get(student.pk, ZERO), ZERO
        )
        owing_lines = [
            line for line in schedule.statement_for(student) if line.balance > ZERO
        ]
        first = min(owing_lines, key=lambda line: line.term.sort_key) if owing_lines else None
        children.append(SplitChild(
            student=student,
            owed=owed,
            oldest=first.term.sort_key if (first and owed > ZERO) else None,
            oldest_label=str(first.term) if (first and owed > ZERO) else "",
        ))
    return children


def oldest_order(children) -> list[SplitChild]:
    """The order "oldest debt first" fills in. The page's preview uses it too."""
    return sorted(
        children,
        key=lambda c: (c.oldest is None, c.oldest or (), -c.owed, c.student.pk),
    )


def _kobo(value) -> int:
    return int((Decimal(value) / KOBO).to_integral_value())


def plan_split(amount, children, mode, custom=None) -> dict:
    """How ``amount`` is shared between ``children``: ``{student_pk: share}``.

    * ``oldest``: the child owing for the earliest term is cleared first, then the
      next; ties go to whoever owes more.
    * ``equal``: the same to each, never more than a child owes; what one child cannot
      take is shared again among the others. A leftover kobo goes to the first child.
    * ``custom``: the amounts typed, ``custom[student_pk]``.
    * ``proportional``: each child in proportion to what they owe.

    Nobody is given more than they owe, and the shares never add up to more than the
    amount. Whatever is not shared stays on the payment as not yet shared. Children
    given nothing are left out of the result.
    """
    amount = Decimal(amount)
    if amount <= ZERO:
        raise SplitError("Enter the amount received first.")
    if not children:
        raise SplitError("Tick at least one child to share this payment with.")

    if mode == SPLIT_CUSTOM:
        custom = custom or {}
        shares = {}
        for child in children:
            share = Decimal(custom.get(child.student.pk) or ZERO)
            if share < ZERO:
                raise SplitError(f"{child.student.full_name}'s share can't be negative.")
            if share > child.owed:
                raise SplitError(
                    f"{child.student.full_name} owes ₦{child.owed:,.2f}, so their share "
                    f"can't be ₦{share:,.2f}."
                )
            if share:
                shares[child.student.pk] = share
        if sum(shares.values(), ZERO) > amount:
            raise SplitError(
                f"The shares add up to more than the ₦{amount:,.2f} received."
            )
        return shares

    left = _kobo(amount)
    room = {child.student.pk: _kobo(child.owed) for child in children}
    given = {pk: 0 for pk in room}

    if mode == SPLIT_OLDEST:
        for child in oldest_order(children):
            take = min(left, room[child.student.pk])
            given[child.student.pk] += take
            left -= take
    elif mode == SPLIT_PROPORTIONAL:
        # Each child's share of what they owe together, rounded down to the kobo;
        # the kobo that rounding leaves go to the largest remainders first.
        total_room = sum(room.values())
        take_all = min(left, total_room)
        if total_room > 0:
            exact = {
                pk: (take_all * room[pk], total_room) for pk in room if room[pk] > 0
            }
            for pk, (num, den) in exact.items():
                given[pk] = num // den
            spare = take_all - sum(given.values())
            by_remainder = sorted(
                exact, key=lambda pk: (-(exact[pk][0] % exact[pk][1]), pk)
            )
            for pk in by_remainder:
                if spare <= 0:
                    break
                if given[pk] < room[pk]:
                    given[pk] += 1
                    spare -= 1
    elif mode == SPLIT_EQUAL:
        open_ = [c.student.pk for c in children if room[c.student.pk] > 0]
        while left > 0 and open_:
            each, extra = divmod(left, len(open_))
            still_open = []
            for index, pk in enumerate(open_):
                want = each + (1 if index < extra else 0)
                take = min(want, room[pk] - given[pk])
                given[pk] += take
                left -= take
                if given[pk] < room[pk]:
                    still_open.append(pk)
            if still_open == open_ and each == 0 and extra == 0:
                break
            open_ = still_open
    else:
        raise SplitError("Choose how to share it.")

    return {pk: Decimal(kobo) * KOBO for pk, kobo in given.items() if kobo > 0}
