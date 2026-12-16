"""One row on the Payments page: a transaction, whoever it was for.

A one-child transaction reads as that child's payment and opens it. A family
transaction reads as the family's, names how many children it was shared
between, and opens the family payment, which is where its shares live.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from .models import STATUS_PILLS, Payment, PaymentStatus, PaymentTransaction


@dataclass(frozen=True)
class TransactionRow:
    txn: PaymentTransaction
    payment: Payment | None      # the child's row, on a one-child transaction
    title: str
    number: str
    href: str
    unshared: Decimal

    @classmethod
    def of(cls, txn: PaymentTransaction, children: list[Payment]) -> TransactionRow:
        if not txn.is_shared and children:
            payment = children[0]
            klass = payment.student.school_class
            title = payment.student.full_name
            if klass:
                title += f" · {klass.display_name}"
            return cls(
                txn=txn, payment=payment, title=title,
                number=f"Receipt {payment.receipt_number}",
                href=payment.get_absolute_url(), unshared=Decimal("0"),
            )
        # A family payment. Count each child once, however many shares they have.
        kids = len({p.student_id for p in children if p.status != PaymentStatus.VOID})
        firsts = []
        for p in children:
            if p.status != PaymentStatus.VOID and p.student.first_name not in firsts:
                firsts.append(p.student.first_name)
        name = (
            txn.family.name if txn.family_id
            else txn.payer_name or (" & ".join(firsts) if 0 < len(firsts) <= 3 else "Shared payment")
        )
        if kids:
            title = f"{name} · {kids} child{'ren' if kids != 1 else ''}"
        else:
            title = name
        used = sum(
            (p.amount for p in children if p.status != PaymentStatus.VOID), Decimal("0")
        )
        unshared = Decimal("0") if txn.status == PaymentStatus.VOID else txn.amount - used
        return cls(
            txn=txn, payment=None, title=title, number=txn.number,
            href=txn.get_absolute_url(), unshared=unshared,
        )

    # What the template reads, the same whichever kind of row it is.

    @property
    def name(self) -> str:
        """The first line on a phone: the child (or the family), without the class."""
        if self.payment is not None:
            return self.payment.student.full_name
        return self.title

    @property
    def meta(self) -> str:
        """The second line on a phone, before the receipt number: class · method."""
        parts = []
        if self.payment is not None and self.payment.student.school_class_id:
            parts.append(self.payment.student.school_class.display_name)
        parts.append(self.txn.get_method_display())
        return " · ".join(parts)

    @property
    def receipt(self) -> str:
        """RCP-000048 or TXN-…, kept whole on one line."""
        return self.number.removeprefix("Receipt ")

    @property
    def status_word(self) -> str:
        """Waiting, Confirmed or Voided: the word beside the dot."""
        return {
            PaymentStatus.PENDING: "Waiting",
            PaymentStatus.CONFIRMED: "Confirmed",
            PaymentStatus.VOID: "Voided",
        }.get(self.txn.status, self.txn.get_status_display())

    @property
    def dot_class(self) -> str:
        return {
            PaymentStatus.PENDING: "status-dot-partial",
            PaymentStatus.CONFIRMED: "status-dot-paid",
        }.get(self.txn.status, "")

    @property
    def status(self) -> str:
        return self.txn.status

    @property
    def status_label(self) -> str:
        if self.txn.status == PaymentStatus.PENDING:
            return "Pending check"
        return self.txn.get_status_display()

    @property
    def pill_class(self) -> str:
        return STATUS_PILLS.get(self.txn.status, "status-unpaid")
