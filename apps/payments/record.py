"""The one "Record a payment" screen: what it checks, and how it saves.

One child or several, cash, transfer or POS, confirmed now or saved for checking
later: it all goes through here, and underneath it is what was there before.

* **One child** is a ``PaymentForm`` and a one-child ``PaymentTransaction``, as every
  other single payment is.
* **Several children** is one transaction from :func:`allocation.receive` and a share
  for each child from :func:`allocation.allocate`, saved together or not at all. It
  needs no family and no module: any children the person may record for. When they
  all belong to one family, and the school has families, the transaction is that
  family's, so it shows on the family's page too.

The screen is two steps, and the second is the server's, not the browser's: the
form is checked, the confirm step shows what will be saved, and that step carries
everything in a signed token. Saving checks it all again, because a balance can
move between the two.

``Payment`` stays the only thing a balance reads. Nothing here works one out.
"""

from __future__ import annotations

import posixpath
import uuid
from dataclasses import dataclass
from decimal import Decimal

from django import forms
from django.core import signing
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.db import transaction
from django.utils import timezone
from django.utils.datastructures import MultiValueDict

from apps.core import modules
from apps.core.forms import MoneyField, MoneyInput, StyledFormMixin, clean_money_text
from apps.core.roles import Scope, scope_for
from apps.core.tenancy import TenantContext
from apps.families.models import FamilyMembership
from apps.fees.models import Term
from apps.students.models import Student, StudentStatus

from . import allocation, duplicates
from .forms import PaymentForm, picker_label, validate_receipt_upload
from .models import (
    Payment,
    PaymentLabel,
    PaymentMethod,
    PaymentStatus,
    PaymentTransaction,
    TransactionKind,
)

ZERO = Decimal("0")

#: The ways money reaches the bursary, as chips. "Other" stays on old rows only.
METHODS = (
    (PaymentMethod.CASH, "Cash"),
    (PaymentMethod.TRANSFER, "Transfer"),
    (PaymentMethod.POS, "POS"),
)
#: A bank reference is how a transfer or a card payment is found again.
NEEDS_REFERENCE = {PaymentMethod.TRANSFER, PaymentMethod.POS}

#: Enough for any family; a typo can't add the whole class.
MAX_CHILDREN = 12

#: How long the confirm step stays good. A page left open over lunch is checked again.
TOKEN_MAX_AGE = 60 * 60
TOKEN_SALT = "payments.record"


def is_owner(user) -> bool:
    """School owners and the platform: any campus, and they may choose credit."""
    return scope_for(TenantContext.from_user(user).role) is not Scope.BRANCH


def chosen_students(pks) -> list[Student]:
    """The children named, in the order named, through the tenant-scoped manager.

    Another school's child, or another campus's for campus staff, names nobody.
    """
    wanted = []
    for value in pks:
        value = str(value).strip()
        if value.isdigit() and int(value) not in wanted:
            wanted.append(int(value))
    wanted = wanted[:MAX_CHILDREN]
    found = {
        s.pk: s for s in Student.objects.filter(pk__in=wanted, status=StudentStatus.ACTIVE)
        .select_related("school_class", "branch__school")
    }
    return [found[pk] for pk in wanted if pk in found]


def family_of(students):
    """The family all of these children are in, when the school has families."""
    if not students:
        return None
    school_id = students[0].school_id
    if "families" not in modules.enabled_for_school(school_id):
        return None
    families = None
    for student in students:
        ids = set(
            FamilyMembership.all_objects.filter(
                student=student, ended_at__isnull=True
            ).values_list("family_id", flat=True)
        )
        families = ids if families is None else families & ids
        if not families:
            return None
    if len(families) != 1:
        return None
    from apps.families.models import Family

    return Family.all_objects.filter(pk=families.pop()).first()


def siblings_to_suggest(student, chosen_ids=()) -> list[allocation.SplitChild]:
    """Brothers and sisters who owe, offered as "Add [name] to this payment".

    Only the child's own family, and only when the school has families: nothing is
    ever matched on a surname.
    """
    if "families" not in modules.enabled_for_school(student.school_id):
        return []
    family_ids = FamilyMembership.objects.filter(
        student=student, ended_at__isnull=True
    ).values_list("family_id", flat=True)
    sibling_ids = (
        FamilyMembership.objects.filter(family_id__in=list(family_ids), ended_at__isnull=True)
        .exclude(student_id=student.pk)
        .exclude(student_id__in=list(chosen_ids))
        .values_list("student_id", flat=True)
    )
    siblings = list(
        Student.objects.filter(pk__in=list(sibling_ids), status=StudentStatus.ACTIVE)
        .select_related("school_class", "branch").order_by("last_name", "first_name")
    )
    return [c for c in allocation.split_children(siblings) if c.owed > ZERO]


def fingerprint(children: list[allocation.SplitChild]) -> str:
    """Changes whenever what any of these children owes does, or a payment lands."""
    counts = {}
    for row in Payment.all_objects.filter(
        student_id__in=[c.student.pk for c in children]
    ).exclude(status=PaymentStatus.VOID).values_list("student_id", flat=True):
        counts[row] = counts.get(row, 0) + 1
    return "|".join(
        f"{c.student.pk}:{c.owed}:{counts.get(c.student.pk, 0)}" for c in children
    )


def stage_receipt(upload, school_id) -> str:
    """Keep the slip while the confirm step is open, and return where it is.

    Saved where every receipt goes, under the school's own folder in the private
    bucket, so it is gated exactly as the payment's slip will be.
    """
    name = posixpath.basename(upload.name or "slip")[-80:]
    return default_storage.save(f"receipts/{school_id}/{uuid.uuid4().hex[:12]}-{name}", upload)


@dataclass
class Share:
    child: allocation.SplitChild
    amount: Decimal

    @property
    def student(self):
        return self.child.student

    @property
    def owed_after(self) -> Decimal:
        return max(self.child.owed - self.amount, ZERO)

    @property
    def credit(self) -> Decimal:
        return max(self.amount - self.child.owed, ZERO)


class RecordForm(StyledFormMixin, forms.Form):
    """Step one. The children come in as ``children`` (their ids), in order."""

    amount = MoneyField(
        label="Amount received", min_value=Decimal("0.01"),
        error_messages={"required": "Enter the amount received.",
                        "min_value": "A payment has to be more than nothing."},
    )
    method = forms.ChoiceField(
        label="How it was paid", choices=METHODS, widget=forms.RadioSelect,
        error_messages={"required": "Choose how it was paid: cash, transfer or POS."},
    )
    reference = forms.CharField(
        label="Bank reference / session ID", max_length=120, required=False,
        widget=forms.TextInput(attrs={"autocomplete": "off", "autocapitalize": "characters"}),
    )
    date_paid = forms.DateField(
        label="Date paid", input_formats=["%d/%m/%Y", "%Y-%m-%d"],
        widget=forms.DateInput(
            attrs={"placeholder": "dd/mm/yyyy", "inputmode": "numeric", "autocomplete": "off"},
            format="%d/%m/%Y",
        ),
    )
    label = forms.ChoiceField(
        label="What it is for", choices=PaymentLabel.choices, initial=PaymentLabel.SCHOOL_FEES,
    )
    note = forms.CharField(label="Note", max_length=250, required=False)
    receipt = forms.FileField(
        label="Attach a slip", required=False,
        widget=forms.ClearableFileInput(attrs={"accept": "image/*,application/pdf"}),
    )
    share_mode = forms.ChoiceField(
        label="Share it", choices=allocation.RECORD_SPLIT_MODES,
        initial=allocation.SPLIT_PROPORTIONAL, required=False, widget=forms.RadioSelect,
    )
    allow_credit = forms.BooleanField(
        required=False, label="Keep anything above what they owe as credit",
    )

    def __init__(self, *args, user, staged_receipt="", **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.staged_receipt = staged_receipt
        self.fields["date_paid"].initial = timezone.localdate()
        self.can_credit = is_owner(user)
        if not self.can_credit:
            del self.fields["allow_credit"]
        if self.is_bound:
            ids = self.data.getlist("children") if hasattr(self.data, "getlist") else (
                self.data.get("children") or []
            )
        else:
            ids = self.initial.get("children") or []
        self.students = chosen_students(ids)
        self.children = allocation.split_children(self.students)
        for child in self.children:
            self.fields[f"share_{child.student.pk}"] = forms.CharField(
                label=child.student.full_name, required=False,
                widget=MoneyInput(attrs={"class": "field-input", "placeholder": "0"}),
            )
        self.shares: list[Share] = []
        self.family = None

    # -- reading it back ---------------------------------------------------

    @property
    def is_shared(self) -> bool:
        return len(self.children) > 1

    @property
    def total_owed(self) -> Decimal:
        return sum((c.owed for c in self.children), ZERO)

    def custom_value(self, child) -> str:
        return self.data.get(f"share_{child.student.pk}", "") if self.is_bound else ""

    # -- checking it -------------------------------------------------------

    def clean_receipt(self):
        return validate_receipt_upload(self.cleaned_data.get("receipt"))

    def clean_reference(self):
        return " ".join(self.cleaned_data.get("reference", "").split())

    def clean_date_paid(self):
        day = self.cleaned_data["date_paid"]
        if day > timezone.localdate():
            raise ValidationError("That date is in the future.")
        return day

    def clean(self):
        cleaned = super().clean()
        if not self.students:
            self.add_error(None, "Find the child this payment is for.")
            return cleaned
        if len({s.school_id for s in self.students}) > 1:
            self.add_error(None, "These children are at different schools.")
            return cleaned
        for student in self.students:
            if not allocation.may_allocate_to(self.user, student):
                self.add_error(None, f"{student.full_name} is at another campus. Ask the school owner.")
                return cleaned
            if not Term.objects.filter(branch_id=student.branch_id, is_current=True).exists():
                self.add_error(
                    None,
                    f"{student.branch.name} has no current term, so there is nothing to credit "
                    f"this payment to. Mark a term as current first.",
                )
                return cleaned

        method = cleaned.get("method")
        if method in NEEDS_REFERENCE and not cleaned.get("reference"):
            self.add_error(
                "reference",
                "Enter the bank reference or session ID. It is how this payment is found "
                "again, and how a second entry of it is caught.",
            )
        if method == PaymentMethod.CASH:
            cleaned["reference"] = ""

        amount = cleaned.get("amount")
        if amount is None:
            return cleaned
        credit = bool(cleaned.get("allow_credit")) and self.can_credit
        try:
            self.shares = self._plan(amount, cleaned.get("share_mode"), credit)
        except ValidationError as refused:
            self.add_error("amount", refused)
        self.family = family_of(self.students) if self.is_shared else None
        return cleaned

    def _plan(self, amount, mode, credit) -> list[Share]:
        if not self.is_shared:
            child = self.children[0]
            if amount > child.owed and not credit:
                raise ValidationError(self._too_much_one(child))
            return [Share(child, amount)]

        mode = mode or allocation.SPLIT_PROPORTIONAL
        if mode == allocation.SPLIT_CUSTOM:
            typed = {}
            for child in self.children:
                text = clean_money_text(self.custom_value(child))
                try:
                    typed[child.student.pk] = Decimal(text) if text else ZERO
                except Exception:
                    raise ValidationError(f"{child.student.full_name}'s share isn't an amount.")
                if typed[child.student.pk] < ZERO:
                    raise ValidationError(f"{child.student.full_name}'s share can't be negative.")
                if typed[child.student.pk] > child.owed and not credit:
                    raise ValidationError(
                        f"{child.student.full_name} owes {_naira(child.owed)}, so their share "
                        f"can't be {_naira(typed[child.student.pk])}."
                    )
            shared = sum(typed.values(), ZERO)
            if shared != amount:
                raise ValidationError(
                    f"Shared {_naira(shared)} of {_naira(amount)}. The shares must add up to "
                    f"the amount received."
                )
            return [Share(c, typed[c.student.pk]) for c in self.children if typed[c.student.pk]]

        try:
            plan = allocation.plan_split(amount, self.children, mode)
        except allocation.SplitError as error:
            raise ValidationError(str(error))
        shares = [Share(c, plan.get(c.student.pk, ZERO)) for c in self.children]
        left = amount - sum((s.amount for s in shares), ZERO)
        if left > ZERO:
            if not credit:
                raise ValidationError(
                    f"That is {_naira(left)} more than these children owe together "
                    f"({_naira(self.total_owed)}, less anything already waiting to be checked)."
                    + (" Tick “keep as credit” to keep the rest." if self.can_credit else "")
                )
            # The rest goes to the first child named, as their credit.
            shares[0].amount += left
        return [s for s in shares if s.amount > ZERO]

    def _too_much_one(self, child) -> str:
        naira = _naira
        pending = sum(
            Payment.all_objects.filter(
                student=child.student, status=PaymentStatus.PENDING
            ).values_list("amount", flat=True),
            ZERO,
        )
        message = f"That is more than {child.student.full_name} owes: {naira(child.owed)}"
        if pending:
            message += f", after {naira(pending)} already waiting to be checked"
        message += "."
        if self.can_credit:
            message += " Tick “keep as credit” to keep the difference as their credit."
        return message

    # -- the confirm step --------------------------------------------------

    def duplicate(self, exclude_transaction_ids=()):
        cleaned = self.cleaned_data
        return duplicates.find_duplicate(
            school_id=self.students[0].school_id,
            students=self.students,
            amount=cleaned["amount"],
            date_paid=cleaned["date_paid"],
            reference=cleaned.get("reference", ""),
            exclude_transaction_ids=exclude_transaction_ids,
        )

    def token(self, *, nonce=None) -> str:
        """Everything the confirm step will save, signed so it can't be altered."""
        cleaned = self.cleaned_data
        if cleaned.get("receipt"):
            # A new upload replaces a slip kept from before; staged once, then carried.
            self.staged_receipt = stage_receipt(cleaned["receipt"], self.students[0].school_id)
            cleaned["receipt"] = None
        receipt = self.staged_receipt
        payload = {
            "children": [s.pk for s in self.students],
            "amount": str(cleaned["amount"]),
            "method": cleaned["method"],
            "reference": cleaned.get("reference", ""),
            "date_paid": cleaned["date_paid"].isoformat(),
            "label": cleaned["label"],
            "note": cleaned.get("note", ""),
            "share_mode": cleaned.get("share_mode") or "",
            "allow_credit": bool(cleaned.get("allow_credit")),
            "custom": {str(c.student.pk): self.custom_value(c) for c in self.children},
            "receipt": receipt,
            "user": self.user.pk,
            "nonce": nonce or uuid.uuid4().hex,
            "seen": fingerprint(self.children),
        }
        return signing.dumps(payload, salt=TOKEN_SALT, compress=True)

    @classmethod
    def from_token(cls, token, *, user):
        """The form as the confirm step showed it, checked again now. Raises
        ``signing.BadSignature`` (or ``SignatureExpired``) for a bad or old token."""
        payload = signing.loads(token, salt=TOKEN_SALT, max_age=TOKEN_MAX_AGE)
        if payload.get("user") != user.pk:
            raise signing.BadSignature("Someone else's page.")
        data = MultiValueDict({
            "children": [str(pk) for pk in payload["children"]],
            "amount": [payload["amount"]],
            "method": [payload["method"]],
            "reference": [payload["reference"]],
            "date_paid": [payload["date_paid"]],
            "label": [payload["label"]],
            "note": [payload["note"]],
            "share_mode": [payload["share_mode"]],
        })
        if payload.get("allow_credit"):
            data["allow_credit"] = "on"
        for pk, value in (payload.get("custom") or {}).items():
            data[f"share_{pk}"] = value
        form = cls(data, user=user, staged_receipt=payload.get("receipt", ""))
        form.payload = payload
        return form

    @property
    def method_label(self) -> str:
        return dict(METHODS).get(self.cleaned_data.get("method"), "")

    # -- saving ------------------------------------------------------------

    def save(self, *, confirm: bool) -> tuple[PaymentTransaction, list[Payment], bool]:
        """The transaction, each child's payment, and whether it repeated one just saved.

        All or nothing: one child's refused share means nothing is saved.
        """
        if self.is_shared:
            return self._save_shared(confirm)
        return self._save_one(confirm)

    def _save_one(self, confirm):
        cleaned = self.cleaned_data
        student = self.students[0]
        form = PaymentForm(data={
            "student": picker_label(student, with_campus=True),
            "amount": str(cleaned["amount"]),
            "date_paid": cleaned["date_paid"].strftime("%d/%m/%Y"),
            "label": cleaned["label"],
            "method": cleaned["method"],
            "reference": cleaned.get("reference", ""),
            "note": cleaned.get("note", ""),
            "confirm_now": "on" if confirm else "",
            # The confirm step asked them to look at the slip before this button.
            "receipt_checked": "on" if confirm else "",
        })
        if not form.is_valid():
            raise allocation.AllocationError(
                " ".join(str(e) for errors in form.errors.values() for e in errors)
            )
        with transaction.atomic():
            duplicates.lock_row(Student, student.pk)
            twin = duplicates.recent_twin(
                Payment.all_objects.filter(
                    student=student, amount=cleaned["amount"], date_paid=cleaned["date_paid"],
                    label=cleaned["label"], method=cleaned["method"],
                    reference=cleaned.get("reference", ""),
                ),
                recorded_by=self.user,
            )
            if twin is not None:
                return twin.transaction, [twin], True
            payment = form.save(commit=False, user=self.user)
            if self.staged_receipt:
                payment.receipt = self.staged_receipt
            payment.save()
        return payment.transaction, [payment], False

    def _save_shared(self, confirm):
        cleaned = self.cleaned_data
        credit = bool(cleaned.get("allow_credit")) and self.can_credit
        branch = self.user.branch if getattr(self.user, "branch_id", None) else self.students[0].branch
        same_money = {
            "amount": cleaned["amount"],
            "date_paid": cleaned["date_paid"],
            "method": cleaned["method"],
            "reference": cleaned.get("reference", ""),
        }
        with transaction.atomic():
            for pk in sorted(s.pk for s in self.students):
                duplicates.lock_row(Student, pk)
            twin = duplicates.recent_twin(
                PaymentTransaction.all_objects.filter(
                    kind=TransactionKind.FAMILY, school_id=self.students[0].school_id,
                    **same_money,
                ),
                recorded_by=self.user,
            )
            if twin is not None:
                return twin, list(Payment.all_objects.filter(transaction=twin).order_by("pk")), True
            txn = allocation.receive(
                **same_money,
                actor=self.user,
                branch=branch,
                family=self.family,
                note=cleaned.get("note", ""),
                receipt=self.staged_receipt or None,
                status=PaymentStatus.CONFIRMED if confirm else PaymentStatus.PENDING,
            )
            payments = [
                allocation.allocate(
                    txn, share.student, share.amount, actor=self.user,
                    label=cleaned["label"], allow_credit=credit,
                )
                for share in self.shares
            ]
        return txn, payments, False


def _naira(amount) -> str:
    from apps.core.templatetags.money import naira

    return naira(amount)


def confirm_existing(payment, *, user):
    """"Confirm that report instead": the parent's pending report counts now."""
    txn = payment.transaction
    if txn is not None and txn.is_shared:
        allocation.confirm(txn, actor=user)
    else:
        with transaction.atomic():
            locked = Payment.all_objects.select_for_update().get(pk=payment.pk)
            if locked.status != PaymentStatus.PENDING:
                raise allocation.AllocationError("That payment is no longer waiting to be checked.")
            locked.confirm(by=user)
    return Payment.all_objects.get(pk=payment.pk)
