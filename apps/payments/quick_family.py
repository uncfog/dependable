"""The Family tab of quick payment: one sum from a parent, shared across their children.

A front for the family flow, not a second one. The money is received with
:func:`allocation.receive` and shared with :func:`allocation.allocate`, the same calls
the family payment pages make, so every rule the owner approved holds here too:

* allocations never exceed what was received;
* money not given to a child is kept, visibly, as unallocated -- it is not refused;
* a child is paid more than they owe only with ``allow_credit`` ticked;
* campus staff share only among children at their campus, and see no more of a
  family than that, beyond a note that it has children elsewhere.

The receiving and the sharing happen in one database transaction, so a refused share
leaves nothing behind: no half-recorded money for someone to find later.
"""

from __future__ import annotations

from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.core.templatetags.money import naira
from apps.families.balances import summary_for
from apps.families.models import Family, FamilyMembership
from apps.schools.models import Branch
from apps.students.models import Student, StudentStatus

from . import allocation, duplicates
from .forms import QUICK_METHODS, SEARCH_MIN_LENGTH, parse_naira
from .models import PaymentMethod, PaymentStatus, PaymentTransaction, TransactionKind

ZERO = Decimal("0")
FAMILY_SEARCH_LIMIT = 8


# ---------------------------------------------------------------------------
# Reading a family for the screen
# ---------------------------------------------------------------------------


def _class_rank(student) -> tuple:
    """Eldest class first: it is the order a parent lists their children in."""
    klass = student.school_class
    return (-klass.level, -klass.year_in_level, student.first_name, student.pk)


def suggested_split(total: Decimal, children) -> dict[int, Decimal]:
    """How ``total`` would be shared if nobody changed it.

    Earlier terms' debts first, as the ledger itself settles them, then this term's;
    within each, the eldest class first. Never more than a child owes: anything left
    over stays unallocated until somebody decides otherwise.
    """
    shares = {row.student.pk: ZERO for row in children}
    left = max(total, ZERO)
    for owed_of in (
        lambda row: row.position.arrears_outstanding,
        lambda row: row.position.outstanding,
    ):
        for row in children:
            give = min(owed_of(row), left)
            shares[row.student.pk] += give
            left -= give
    return shares


def family_card(family, summary=None) -> dict:
    """What the screen shows for one family, and what the script needs to share."""
    summary = summary or summary_for(family)
    children = sorted(summary.children, key=lambda row: _class_rank(row.student))
    owed = sum((row.position.total_owed for row in children), ZERO)
    names = ", ".join(row.student.first_name for row in children)
    count = len(children)
    sub = f"{count} child{'' if count == 1 else 'ren'}"
    if names:
        sub = f"{sub} · {names}"
    if summary.has_children_elsewhere:
        sub = f"{sub} · more at another campus"
    display = family.contact_name or family.name
    words = [w for w in display.replace("Mrs ", "").replace("Mr ", "").split() if w]
    initials = "".join(w[0] for w in words[:2]).upper() or "?"
    return {
        "id": family.pk,
        "name": family.name,
        "contact": family.contact_name,
        "initials": initials,
        "sub": sub,
        "owed": owed,
        "owed_text": naira(owed) if owed > 0 else "Paid up",
        "paid_up": owed <= 0,
        "elsewhere": summary.has_children_elsewhere,
        "children": [
            {
                "id": row.student.pk,
                "name": row.student.full_name,
                "first_name": row.student.first_name,
                "detail": f"{row.student.school_class.display_name} · "
                          f"{row.student.admission_number}",
                "owed": row.position.total_owed,
                "owed_text": naira(row.position.total_owed),
                "arrears": row.position.arrears_outstanding,
                "outstanding": row.position.outstanding,
            }
            for row in children
        ],
    }


def visible_families():
    """Families with at least one active child this account can see."""
    children = Student.objects.filter(status=StudentStatus.ACTIVE).values("pk")
    return Family.objects.filter(
        pk__in=FamilyMembership.all_objects.filter(
            ended_at__isnull=True, student__in=children
        ).values("family")
    )


def search_families(query: str) -> list[dict]:
    """Families matching the parent, the family's name or any visible child's name."""
    query = (query or "").strip()
    if len(query) < SEARCH_MIN_LENGTH:
        return []
    families = visible_families()
    for word in query.split():
        children = Student.objects.filter(status=StudentStatus.ACTIVE).filter(
            Q(first_name__icontains=word) | Q(last_name__icontains=word)
            | Q(other_names__icontains=word) | Q(admission_number__icontains=word)
        ).values("pk")
        families = families.filter(
            Q(name__icontains=word) | Q(contact_name__icontains=word)
            | Q(family_code__icontains=word)
            | Q(pk__in=FamilyMembership.all_objects.filter(
                ended_at__isnull=True, student__in=children
            ).values("family"))
        )
    families = families.order_by("name", "pk")[:FAMILY_SEARCH_LIMIT]
    return [family_card(f) for f in families]


def json_card(card: dict) -> dict:
    """A card for the script. Money travels as strings, so no kobo is lost."""
    return {
        **card,
        "owed": str(card["owed"]),
        "children": [
            {**c, "owed": str(c["owed"]), "arrears": str(c["arrears"]),
             "outstanding": str(c["outstanding"])}
            for c in card["children"]
        ],
    }


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------


class QuickFamilyForm(forms.Form):
    """The total received from a family, its method, and an amount per visible child."""

    family = forms.ModelChoiceField(
        queryset=Family.objects.none(),
        error_messages={
            "required": "Choose the family this payment is from.",
            "invalid_choice": "That family is not one you can record a payment for.",
        },
    )
    total = forms.CharField(
        label="Total received", error_messages={"required": "Type the total received."}
    )
    method = forms.ChoiceField(
        choices=[(m.value, m.label) for m in QUICK_METHODS],
        initial=PaymentMethod.TRANSFER,
        widget=forms.RadioSelect,
    )
    allow_credit = forms.BooleanField(
        required=False, label="Keep anything above what a child owes as their credit"
    )

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields["family"].queryset = visible_families()
        self.summary = None
        self.children = []
        family = self.family_chosen()
        if family is not None:
            self.summary = summary_for(family)
            self.children = sorted(
                self.summary.children, key=lambda row: _class_rank(row.student)
            )
        for row in self.children:
            self.fields[self.share_name(row.student)] = forms.CharField(required=False)

    def family_chosen(self):
        """The family named by the POST, or by ``initial`` on a GET. Scoped."""
        if hasattr(self, "_chosen"):
            return self._chosen
        raw = self.data.get("family") if self.is_bound else self.initial.get("family")
        if isinstance(raw, Family):
            raw = raw.pk
        try:
            found = self.fields["family"].queryset.filter(pk=int(raw)).first() if raw else None
        except (TypeError, ValueError):
            found = None
        self._chosen = found
        return found

    @staticmethod
    def share_name(student) -> str:
        return f"share_{student.pk}"

    @staticmethod
    def share_name_for_id(student_id) -> str:
        return f"share_{student_id}"

    def clean_total(self) -> Decimal:
        total = parse_naira(self.cleaned_data.get("total"))
        if total is None:
            raise ValidationError("Type the amount in naira, like 45,000.")
        if total <= 0:
            raise ValidationError("A payment has to be more than nothing.")
        if total >= Decimal("10000000000"):
            raise ValidationError("That amount is too large to be one payment.")
        return total

    def clean(self):
        cleaned = super().clean()
        shares = {}
        for row in self.children:
            name = self.share_name(row.student)
            raw = (cleaned.get(name) or "").strip()
            if not raw:
                continue
            amount = parse_naira(raw)
            if amount is None:
                self.add_error(name, "Type the amount in naira, like 45,000.")
            elif amount > 0:
                shares[row.student.pk] = amount
        self.shares = shares

        total = cleaned.get("total")
        if total is not None and not self.errors:
            given = sum(shares.values(), ZERO)
            if given > total:
                raise ValidationError(
                    f"{naira(given - total)} more is shared out than was received. "
                    f"Lower a child's amount, or raise the total."
                )
            over = [
                row.student.first_name for row in self.children
                if shares.get(row.student.pk, ZERO) > row.position.total_owed
            ]
            if over and not cleaned.get("allow_credit"):
                self.add_error(
                    "allow_credit",
                    f"{', '.join(over)} would be paid more than they owe. Tick the box "
                    f"to keep the extra as credit, or lower the amount.",
                )
        if not self.errors and self.campus() is None:
            raise ValidationError(
                "Choose which campus took this money on the full family payment form."
            )
        return cleaned

    def campus(self):
        """Where the money was taken. Campus staff: their own, whatever is sent."""
        if self.user.branch_id:
            return self.user.branch
        branches = list(Branch.objects.all()[:2])
        if len(branches) == 1:
            return branches[0]
        receiving = {
            row.student.branch_id for row in self.children
            if self.shares.get(row.student.pk)
        } or {row.student.branch_id for row in self.children}
        if len(receiving) == 1:
            return next(row.student.branch for row in self.children
                        if row.student.branch_id in receiving)
        return None

    @property
    def unshared(self) -> Decimal:
        return self.cleaned_data["total"] - sum(self.shares.values(), ZERO)

    def save(self, *, actor) -> tuple[PaymentTransaction, bool]:
        """The family payment, and whether it repeats one just recorded.

        Raises :class:`~apps.payments.allocation.AllocationError` with ``.student``
        set, having saved nothing.
        """
        cleaned = self.cleaned_data
        family = cleaned["family"]
        today = timezone.localdate()
        same_money = {
            "family": family,
            "amount": cleaned["total"],
            "date_paid": today,
            "method": cleaned["method"],
            "reference": "",
        }
        by_id = {row.student.pk: row.student for row in self.children}
        with transaction.atomic():
            duplicates.lock_row(Family, family.pk)
            twin = duplicates.recent_twin(
                PaymentTransaction.all_objects.filter(kind=TransactionKind.FAMILY, **same_money),
                recorded_by=actor,
            )
            if twin is not None:
                return twin, True
            txn = allocation.receive(
                **same_money, actor=actor, branch=self.campus(),
                status=PaymentStatus.CONFIRMED,
            )
            for student_id, amount in self.shares.items():
                try:
                    allocation.allocate(
                        txn, by_id[student_id], amount, actor=actor,
                        allow_credit=cleaned["allow_credit"],
                    )
                except allocation.AllocationError as refused:
                    refused.student = by_id[student_id]
                    raise
            return txn, False
