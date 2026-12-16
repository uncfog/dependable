"""The parent app: parents find their child's school, confirm who they are and pay.

Parents are not staff. They have no ``accounts.User``, no role and no tenant: a
parent can have children at two schools, and nothing they do may widen what any
member of staff sees. So they get their own small identity here, signed in with
their phone number and a code SchoolCord shows on the screen (nothing is texted),
and their own session key (see :mod:`.signin`).

Because the code proves presence, not that the person holds the phone, a phone
number alone never opens anyone's children. A browser sees an account's children
only once it is a :class:`ParentDevice` of that account, and it becomes one only by
passing the "Is this your child?" check on it.

What a parent can see is decided by :class:`ParentLink` and nothing else. A link
is made only when the parent has proved, on the "Is this your child?" step, that
they hold the phone number the school has on file for that child. Everything the
parent screens read goes through those links, never through a search.

Money is not held here. A parent who pays reports a bank transfer, and that report
becomes an ordinary *pending* ``payments.Payment`` per child, which the bursar
checks against the bank in Pending receipts exactly as they check a slip handed in
at the window. :class:`ParentPayment` only remembers which payments one report
made, so the parent's receipt can show them together.
"""

from __future__ import annotations

import secrets

from django.db import models
from django.utils import timezone

from apps.core.models import TenantScopedModel, TimeStampedModel

#: No 0/O, 1/I/L: a pay code is read off a fee slip and typed into a narration box.
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"


#: What a pay code starts with: "CD" for SchoolCord. Read off a fee slip and typed into
#: a bank narration, so short.
CODE_PREFIX = "CD-"
#: New codes: 7 characters from a 31-letter alphabet, about 27 billion codes, so
#: guessing one is hopeless under the look-up limits (signin.PAYCODE_*).
PAY_CODE_LENGTH = 7
#: Codes made before December 2026 have 5. They stay valid: they are printed on
#: fee slips already.
LEGACY_CODE_LENGTH = 5


def random_code(length: int = PAY_CODE_LENGTH) -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(length))


def new_pay_code_body() -> str:
    """A new code's characters. Never starting "CD", so a code typed without its
    prefix can't be read as an older code typed with it (see normalise_code)."""
    while True:
        body = random_code()
        if not body.startswith(CODE_PREFIX.rstrip("-")):
            return body


class ParentAccount(TimeStampedModel):
    """One parent or guardian, known by the phone number they signed in with."""

    #: Local form, ``08031234567``. Proved by a code sent to it.
    phone = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=160, blank=True)
    last_signed_in_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["phone"]

    def __str__(self) -> str:
        return self.name or self.phone

    @property
    def phone_display(self) -> str:
        from apps.students.validators import format_phone

        return format_phone(self.phone)

    def active_links(self):
        return self.links.filter(ended_at__isnull=True)


class SignInCode(models.Model):
    """A six-digit code SchoolCord shows on the sign-in screen. Stored hashed, short-lived."""

    phone = models.CharField(max_length=20, db_index=True)
    code_hash = models.CharField(max_length=128)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"code for {self.phone}"

    @property
    def is_live(self) -> bool:
        return self.used_at is None and timezone.now() < self.expires_at


class ParentDevice(models.Model):
    """A browser that passed the child check for this account, so may see its children.

    The browser holds ``"<pk>:<token>"`` in a signed cookie; only a hash of the token
    is kept here. Ending a device (``ended_at``) makes the browser ask again.
    """

    parent = models.ForeignKey(ParentAccount, on_delete=models.CASCADE, related_name="devices")
    token_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(default=timezone.now)
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-last_seen_at"]

    def __str__(self) -> str:
        return f"device of {self.parent}"


class ParentLink(TimeStampedModel):
    """A parent may see, and pay for, this child. Made only after the phone check."""

    parent = models.ForeignKey(ParentAccount, on_delete=models.CASCADE, related_name="links")
    student = models.ForeignKey(
        "students.Student", on_delete=models.CASCADE, related_name="parent_links"
    )
    school = models.ForeignKey(
        "schools.School", on_delete=models.CASCADE, related_name="parent_links"
    )
    #: How the parent proved it: the last digits of the number on file, the number
    #: they signed in with being the one on file, or a sibling the school linked.
    how = models.CharField(max_length=20, default="digits")
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["student__last_name", "student__first_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["parent", "student"],
                condition=models.Q(ended_at__isnull=True),
                name="one_live_parent_link_per_child",
            )
        ]

    def __str__(self) -> str:
        return f"{self.parent} → {self.student_id}"


class PayCode(models.Model):
    """A child's pay code, e.g. ``CD-4F7K2``.

    On the fee slip, shared by a family with anyone paying for them, and typed in a
    transfer's narration so the bursar can tell whose money it is. A row of its own
    rather than a column on the student, so the busiest table is left alone and a
    code is only made for a child once somebody asks for it.
    """

    student = models.OneToOneField(
        "students.Student", on_delete=models.CASCADE, related_name="pay_code"
    )
    code = models.CharField(max_length=12, unique=True)
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return self.code


class SplitRule(models.TextChoices):
    PROPORTIONAL = "proportional", "In proportion to what each owes"
    EQUAL = "equal", "Equally between children"
    OLDEST = "oldest", "Oldest debt first"


SPLIT_RULE_HINTS = {
    SplitRule.PROPORTIONAL: "The child with the bigger balance gets the bigger share.",
    SplitRule.EQUAL: "Every child gets the same share, never more than they owe.",
    SplitRule.OLDEST: "The child owing for the earliest term is cleared first.",
}


class ParentAppSettings(TimeStampedModel):
    """A school's rules for the parent app. Absent means the defaults."""

    school = models.OneToOneField(
        "schools.School", on_delete=models.CASCADE, related_name="parent_app_settings"
    )
    split_rule = models.CharField(
        max_length=20, choices=SplitRule.choices, default=SplitRule.PROPORTIONAL
    )

    def __str__(self) -> str:
        return f"Parent app settings for {self.school_id}"


class ParentPaymentStatus(models.TextChoices):
    PENDING = "pending", "Waiting for the school to check"
    CONFIRMED = "confirmed", "Confirmed by the school"
    PARTLY = "partly", "Partly confirmed"
    VOID = "void", "Not found by the school"


class ParentPayment(TimeStampedModel):
    """One payment a parent (or anyone with a pay code) reported in the app.

    The money itself is the ``payments.Payment`` rows in ``payments``, one per
    child, pending until the bursar checks them. This row's own status is never
    stored: it is read from theirs, so a payment confirmed or voided at the bursary
    shows that way here the moment it happens.
    """

    reference = models.CharField(max_length=16, unique=True)
    school = models.ForeignKey(
        "schools.School", on_delete=models.CASCADE, related_name="parent_payments"
    )
    #: Empty when someone paid with a pay code without signing in.
    parent = models.ForeignKey(
        ParentAccount, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="payments",
    )
    payer_name = models.CharField(max_length=160, blank=True)
    payer_phone = models.CharField(max_length=20, blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    is_part = models.BooleanField(default=False)
    via_code = models.BooleanField(default=False)
    #: What the parent was asked to type in the transfer's narration.
    narration = models.CharField(max_length=40, blank=True)
    payments = models.ManyToManyField("payments.Payment", related_name="parent_reports")

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return self.reference

    def child_payments(self):
        """Its payments. Through ``all_objects``: a parent has no tenant, and the
        related manager would scope them away."""
        from apps.payments.models import Payment

        return Payment.all_objects.filter(parent_reports=self)

    @property
    def status(self) -> str:
        from apps.payments.models import PaymentStatus

        states = set(self.child_payments().values_list("status", flat=True))
        if not states or states == {PaymentStatus.VOID}:
            return ParentPaymentStatus.VOID if states else ParentPaymentStatus.PENDING
        live = states - {PaymentStatus.VOID}
        if live == {PaymentStatus.CONFIRMED}:
            return ParentPaymentStatus.CONFIRMED
        if PaymentStatus.CONFIRMED in live:
            return ParentPaymentStatus.PARTLY
        return ParentPaymentStatus.PENDING

    @property
    def status_label(self) -> str:
        return ParentPaymentStatus(self.status).label

    @property
    def pill_class(self) -> str:
        return {
            ParentPaymentStatus.CONFIRMED: "status-paid",
            ParentPaymentStatus.PARTLY: "status-partial",
            ParentPaymentStatus.PENDING: "status-pending",
        }.get(self.status, "status-void")


class NumberRequestStatus(models.TextChoices):
    OPEN = "open", "Waiting"
    SAVED = "saved", "Number saved"
    DISMISSED = "dismissed", "Dismissed"


class NumberRequest(TenantScopedModel):
    """"Ask the school to add my number": a parent whose phone found no child.

    Sent from the parent's side with no sign-in, so it names a child only as the
    parent typed it. Nothing here is shown back to the parent, and nothing on the
    child's record changes until a member of staff matches it to a child and
    saves the number (as the second number, ``Student.parent_phone_alt``).

    The campus comes from the class the parent picked, so each campus's bursar
    sees their own; a request with no class is school-wide.
    """

    child_name = models.CharField(max_length=160)
    school_class = models.ForeignKey(
        "academics.Class", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="number_requests",
    )
    #: Local form, ``08031234567``.
    phone = models.CharField(max_length=20)
    status = models.CharField(
        max_length=12, choices=NumberRequestStatus.choices, default=NumberRequestStatus.OPEN,
    )
    #: The child the number was saved to.
    student = models.ForeignKey(
        "students.Student", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="number_requests",
    )
    handled_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    handled_at = models.DateTimeField(null=True, blank=True)

    class Meta(TenantScopedModel.Meta):
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.child_name} · {self.phone}"

    @property
    def phone_display(self) -> str:
        from apps.students.validators import format_phone

        return format_phone(self.phone)
