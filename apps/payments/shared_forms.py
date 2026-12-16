"""Forms for family payments. The rules stay in :mod:`apps.payments.allocation`."""

from __future__ import annotations

from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError
from django.db import transaction

from apps.core.forms import StyledFormMixin

from . import allocation
from .models import PaymentLabel, PaymentStatus, PaymentTransaction

MINIMUM = Decimal("0.01")


def _money_input() -> forms.NumberInput:
    # The class by hand: the mixin styles fields that exist when the form is built,
    # and the per-child boxes are added after that.
    return forms.NumberInput(attrs={
        "class": "field-input", "step": "0.01", "min": "0.01", "inputmode": "decimal",
        "placeholder": "0",
    })


def fingerprint(txn: PaymentTransaction) -> str:
    """Changes whenever the shares do, so a page can tell it has gone out of date."""
    rows = txn.shares()
    return f"{rows.count()}:{txn.allocated}:{rows.filter(status=PaymentStatus.VOID).count()}"


class ShareForm(StyledFormMixin, forms.Form):
    """An amount per child. All of them are saved, or none."""

    seen = forms.CharField(widget=forms.HiddenInput)
    label = forms.ChoiceField(
        label="What is it for?", choices=PaymentLabel.choices, initial=PaymentLabel.SCHOOL_FEES
    )
    allow_credit = forms.BooleanField(
        required=False, label="Yes, keep anything above what they owe as their credit"
    )

    def __init__(self, *args, txn, children, **kwargs):
        super().__init__(*args, **kwargs)
        self.txn = txn
        self.fields["seen"].initial = fingerprint(txn)
        self.children = children
        for row in children:
            self.fields[self._name(row)] = forms.DecimalField(
                label=row.student.full_name, required=False, max_digits=12, decimal_places=2,
                min_value=MINIMUM, widget=_money_input(),
            )

    @staticmethod
    def _name(row) -> str:
        return f"share_{row.student.pk}"

    def rows(self):
        return [(row, self[self._name(row)]) for row in self.children]

    def is_out_of_date(self) -> bool:
        return self.data.get("seen") != fingerprint(self.txn)

    def clean(self):
        cleaned = super().clean()
        if not self.errors and not self._amounts():
            raise ValidationError("Enter an amount for at least one child.")
        return cleaned

    def _amounts(self):
        pairs = ((row, self.cleaned_data.get(self._name(row))) for row in self.children)
        return [(row, amount) for row, amount in pairs if amount]

    def save(self, *, actor) -> Decimal:
        """Raises :class:`~apps.payments.allocation.AllocationError` with ``.student`` set."""
        total = Decimal("0")
        with transaction.atomic():
            for row, amount in self._amounts():
                try:
                    allocation.allocate(
                        self.txn, row.student, amount, actor=actor,
                        label=self.cleaned_data["label"],
                        allow_credit=self.cleaned_data["allow_credit"],
                    )
                except allocation.AllocationError as refused:
                    refused.student = row.student
                    raise
                total += amount
        return total


class MoveForm(StyledFormMixin, forms.Form):
    to_student = forms.ChoiceField(label="Move it to")
    reason = forms.CharField(
        label="Why?", max_length=250,
        help_text="Kept on the record, so it explains itself later.",
    )
    allow_credit = forms.BooleanField(
        required=False, label="Yes, keep anything above what they owe as their credit"
    )

    def __init__(self, *args, children, **kwargs):
        super().__init__(*args, **kwargs)
        self.children = {row.student.pk: row.student for row in children}
        self.fields["to_student"].choices = [("", "Choose a child")] + [
            (row.student.pk, row.student.full_name) for row in children
        ]

    def student(self):
        return self.children[int(self.cleaned_data["to_student"])]
