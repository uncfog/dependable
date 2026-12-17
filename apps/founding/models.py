"""A school applying to be one of the founding schools.

Holds the school's details and the person to reach, and nothing about any
parent or child: the "parents still owed" answer is a single count.
"""

from __future__ import annotations

import uuid

from django.db import models



class Role(models.TextChoices):
    PROPRIETOR = "proprietor", "Proprietor"
    PRINCIPAL = "principal", "Principal"
    BURSAR = "bursar", "Bursar"


class ParentsPay(models.TextChoices):
    TRANSFER = "transfer", "Bank transfer"
    CASH = "cash", "Cash at the school"
    POS = "pos", "POS at the school"
    MIXED = "mixed", "A mix of these"


class RecordedHow(models.TextChoices):
    PAPER = "paper", "Paper receipts and a ledger"
    SPREADSHEET = "spreadsheet", "Excel or another spreadsheet"
    SOFTWARE = "software", "School software"
    OTHER = "other", "Another way"


class FeesHandledBy(models.TextChoices):
    PROPRIETOR = "proprietor", "The proprietor"
    PRINCIPAL = "principal", "The principal"
    BURSAR = "bursar", "A bursar or accountant"
    OTHER = "other", "Someone else"


class Status(models.TextChoices):
    NEW = "new", "New"
    QUOTED = "quoted", "Quoted"
    SLOT_PAID = "slot_paid", "Slot paid"
    ONBOARDED = "onboarded", "Onboarded"
    DECLINED = "declined", "Declined"


class FoundingApplication(models.Model):
    #: In the thank-you page's address, so one applicant can't read another's quote.
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    school_name = models.CharField(max_length=200)
    area = models.CharField("state / area", max_length=160)
    contact_name = models.CharField("your name", max_length=160)
    role = models.CharField("your role", max_length=12, choices=Role.choices)
    whatsapp = models.CharField("WhatsApp number", max_length=20)
    email = models.EmailField()

    # Ranges are checked by the form, from config, so changing a limit there
    # needs no migration.
    students = models.PositiveIntegerField("number of students")
    average_fee = models.PositiveIntegerField("average term fee (₦)")
    parents_pay = models.CharField("how parents pay now", max_length=12, choices=ParentsPay.choices)
    recorded_how = models.CharField("how payments are recorded now", max_length=12, choices=RecordedHow.choices)
    parents_owed = models.PositiveIntegerField("parents still owing at the end of last term")
    fees_handled_by = models.CharField("who handles fees", max_length=12, choices=FeesHandledBy.choices)
    can_do_setup_call = models.BooleanField("can do a 30-minute setup call")
    has_alert_email_access = models.BooleanField("has access to the bank-alert email")
    #: The label from config.START_TERMS, stored as text so each round's terms
    #: can change without a migration.
    start_term = models.CharField("desired start term", max_length=80)
    paying_account_name = models.CharField("name on the bank account they will pay from", max_length=160)
    slot_fee_agreed = models.BooleanField("agreed to the slot fee", default=False)

    tier = models.PositiveSmallIntegerField(null=True, blank=True)
    quote_price = models.PositiveIntegerField("quote price (₦ a term)", null=True, blank=True)
    quote_slot_fee = models.PositiveIntegerField("quote slot fee (₦)", null=True, blank=True)
    quote_expires_at = models.DateTimeField("quote expiry", null=True, blank=True)

    status = models.CharField(max_length=12, choices=Status.choices, default=Status.NEW, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "founding application"

    def __str__(self) -> str:
        return f"{self.school_name} · {self.contact_name}"

    @property
    def fees_per_term(self) -> int:
        return self.students * self.average_fee

    @property
    def first_term_balance(self) -> int | None:
        if self.quote_price is None or self.quote_slot_fee is None:
            return None
        return self.quote_price - self.quote_slot_fee
