"""A school applying to be one of the founding schools.

Holds the school's details and the person to reach, and nothing about any
parent or child. Prices come from PricingTier rows and PioneerSettings, both
edited in the admin, so a price change needs no deploy.
"""

from __future__ import annotations

import datetime

import uuid

from django.db import models



class CollectsFees(models.TextChoices):
    TRANSFER = "transfer", "Bank transfer"
    CASH = "cash", "Cash at the school"
    POS = "pos", "POS at the school"
    MIXED = "mixed", "A mix of these"


class Status(models.TextChoices):
    NEW = "new", "New"
    QUOTED = "quoted", "Quoted"
    #: Applied when no founding places were left: priced, but not asked to pay.
    WAITING = "waiting", "Waiting list"
    SLOT_PAID = "slot_paid", "Slot paid"
    APPROVED = "approved", "Approved"
    ONBOARDED = "onboarded", "Onboarded"
    DECLINED = "declined", "Declined"
    EXPIRED = "expired", "Quote expired"


#: The statuses that hold one of the founding places: paying takes a place.
HOLDS_A_PLACE = (Status.SLOT_PAID, Status.APPROVED, Status.ONBOARDED)


class PioneerApplication(models.Model):
    """A school asking to join. Never an account: nothing here can sign in.

    A School and its first admin are created from it in one place only, the
    admin's Approve action (:func:`apps.founding.approval.approve`), which links
    them back through ``school``.
    """

    #: Signed into the quote page's link (see ``tokens.py``); never shown on its own.
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    school_name = models.CharField(max_length=200)
    contact_name = models.CharField("your name", max_length=160)
    phone = models.CharField("phone number", max_length=20)
    email = models.EmailField(blank=True)
    state = models.CharField(max_length=40, blank=True)
    city = models.CharField("city or local government", max_length=80, blank=True)
    #: "City, State" for an application made with the pickers; the words typed
    #: for one made before them (kept as the legacy text). The admin, the
    #: Telegram notice and approval read this one field.
    location = models.CharField("location", max_length=160, blank=True)

    # Ranges are checked by the form, so changing a limit needs no migration.
    number_of_students = models.PositiveIntegerField()
    average_fee_per_student = models.PositiveIntegerField("average fee per student, per term (₦)")
    terms_per_year = models.PositiveSmallIntegerField(default=3)
    #: number_of_students x average_fee_per_student, worked out on save.
    expected_fees_collected_per_term = models.PositiveBigIntegerField(editable=False, default=0)

    how_they_collect_fees = models.CharField(max_length=12, choices=CollectsFees.choices)
    biggest_problem = models.TextField("biggest problem with fees", blank=True)
    #: Not asked for by name in the brief: kept, optional, because the bank-alert
    #: reader matches a slot fee by the payer's name. Blank means the contact's
    #: and the school's names are tried instead.
    paying_account_name = models.CharField("name on the account you'll pay from", max_length=160, blank=True)

    tier = models.PositiveSmallIntegerField(null=True, blank=True)
    term_price = models.PositiveIntegerField("price per term (₦)", null=True, blank=True)
    #: Only on applications quoted before passes replaced the slot fee: what
    #: they paid to hold a place, kept so it can be refunded.
    slot_fee = models.PositiveIntegerField("slot fee paid, older quotes (₦)", null=True, blank=True)
    quote_valid_until = models.DateTimeField(null=True, blank=True)
    #: What the quote promised about the price, in words ("12 months", "3 terms"),
    #: saved when it was quoted so a later settings change never rewrites it.
    price_lock = models.CharField("price held for", max_length=40, blank=True)

    status = models.CharField(max_length=12, choices=Status.choices, default=Status.NEW, db_index=True)
    school = models.ForeignKey(
        "schools.School", null=True, blank=True, on_delete=models.SET_NULL, related_name="pioneer_applications",
        help_text="Set when the application is approved and the school is created.",
    )
    slot_paid_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    onboarded_at = models.DateTimeField(null=True, blank=True)
    refunded_at = models.DateTimeField(null=True, blank=True)
    #: Your notes, including one line per status change made from the admin.
    admin_note = models.TextField("notes", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Pioneer application"

    def __str__(self) -> str:
        return f"{self.school_name} · {self.contact_name}"

    def save(self, *args, **kwargs):
        if self.state:
            from apps.core.ng_places import place_text

            self.location = place_text(self.city, self.state)
        self.expected_fees_collected_per_term = (self.number_of_students or 0) * (self.average_fee_per_student or 0)
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and {"number_of_students", "average_fee_per_student"} & set(update_fields):
            kwargs["update_fields"] = {*update_fields, "expected_fees_collected_per_term"}
        super().save(*args, **kwargs)

    def add_note(self, text: str, when=None) -> None:
        from django.utils import timezone

        when = timezone.localtime(when or timezone.now())
        line = f"[{when:%Y-%m-%d %H:%M}] {text}".strip()
        self.admin_note = f"{self.admin_note}\n{line}".strip()

    @property
    def fees_per_term(self) -> int:
        return (self.number_of_students or 0) * (self.average_fee_per_student or 0)

    def quote_has_expired(self, now=None) -> bool:
        """A quote that is still open for payment, past its date."""
        from django.utils import timezone

        if self.status == Status.EXPIRED:
            return True
        if self.status != Status.QUOTED or self.quote_valid_until is None:
            return False
        return (now or timezone.now()) > self.quote_valid_until

    @property
    def payer_names(self) -> list[str]:
        """The names a slot-fee payment could arrive under: the paying account's
        if they gave one, otherwise their own name and the school's."""
        if (self.paying_account_name or "").strip():
            return [self.paying_account_name]
        return [n for n in (self.contact_name, self.school_name) if (n or "").strip()]


class PricingTier(models.Model):
    """One row of the price table. Edit in the admin; no deploy needed.

    A school's tier is the one with the highest ``fees_from`` at or below its
    fees collected per term (see :func:`apps.founding.quote.tier_for`). Naira are
    whole numbers, so "above ₦30M" is written as from ₦30,000,001.
    """

    number = models.PositiveSmallIntegerField(unique=True)
    label = models.CharField(max_length=60, help_text='How the pricing page words the range, e.g. "₦10M to ₦30M".')
    fees_from = models.PositiveBigIntegerField(
        "fees per term from (₦)", unique=True,
        help_text="The lowest fees collected per term in this tier, inclusive.",
    )
    term_price = models.PositiveIntegerField("price per term (₦)")

    class Meta:
        ordering = ["fees_from"]
        verbose_name = "pricing tier"

    def __str__(self) -> str:
        return f"Tier {self.number}: {self.label}"


#: Cache key for ``older_schools_free_until``, read on every signed-in request.
OLDER_FREE_UNTIL_KEY = "founding:older-free-until"


class PioneerSettings(models.Model):
    """The one row of settings for Join the Founding School Cohort. Edit in the admin.

    Credentials stay in environment variables; nothing secret is stored here.
    """

    total_places = models.PositiveSmallIntegerField("Founding School Cohort places", default=15)
    quote_valid_days = models.PositiveSmallIntegerField("quote valid for (days)", default=7)
    price_hold_terms = models.PositiveSmallIntegerField("price held for (terms)", default=3)
    increase_cap_percent = models.PositiveSmallIntegerField("yearly increase cap after that (%)", default=15)
    bank_name = models.CharField(max_length=80, blank=True)
    account_number = models.CharField(max_length=20, blank=True)
    account_name = models.CharField(max_length=160, blank=True)
    whatsapp_number = models.CharField(
        "WhatsApp number", max_length=20, blank=True,
        help_text="International format without +, e.g. 2348135513401. Proof of payment goes here.",
    )
    support_whatsapp_number = models.CharField(
        "support WhatsApp number", max_length=20, blank=True,
        help_text="Where Need help goes. International format without +. Blank uses the built-in number. "
        "Edited from your account settings.",
    )
    support_email = models.EmailField(
        "support email", default="hello@theschoolcord.com",
        help_text="Shown in Help and support. Edited from your account settings.",
    )
    live_chat_url = models.URLField(
        "live chat link", blank=True,
        help_text="Your Tawk.to direct chat link (Administration > Chat widget > Direct chat link). "
        "Blank: Help and support shows no live chat. Edited from your account settings.",
    )
    cohort_closes_on = models.DateField(
        "this group closes on", null=True, blank=True,
        help_text="Prices shown to a school are valid until this date. Blank: valid for the days above.",
    )
    next_cohort_opens_on = models.DateField("next group opens on", null=True, blank=True)
    #: The founding price: this much off every pass for a school's first three terms.
    founding_discount_percent = models.PositiveSmallIntegerField(
        "founding discount (%)", default=40,
        help_text="Off every pass for a Founding School's first three terms. 0 turns it off.",
    )
    #: When terms end, for Term and Three terms passes. The Lagos State 2026/2027
    #: calendar; update them each session. A date in the past rolls on a year.
    first_term_ends_on = models.DateField(
        "first term ends on", default=datetime.date(2026, 12, 18),
        help_text="A Term pass bought in the first term runs to here.",
    )
    second_term_ends_on = models.DateField("second term ends on", default=datetime.date(2027, 4, 16))
    third_term_ends_on = models.DateField("third term ends on", default=datetime.date(2027, 7, 30))
    #: Schools that were on SchoolCord before passes: free to here, then they
    #: pick a pass like everyone else. Blank: they stay on their old plan.
    older_schools_free_until = models.DateField(
        "schools from before passes are free until", null=True, blank=True,
        help_text="After this date, schools that joined before passes are asked to pick one. "
        "Blank: they stay free. Turn passes off on a school to keep it free on purpose.",
    )
    telegram_chat_id = models.CharField(
        "Telegram chat id", max_length=40, blank=True,
        help_text="Where new applications are announced. Blank uses the TELEGRAM_CHAT_ID environment variable.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Pioneer settings"
        verbose_name_plural = "Pioneer settings"

    def __str__(self) -> str:
        return "Pioneer settings"

    def save(self, *args, **kwargs):
        from django.core.cache import cache

        self.pk = 1
        super().save(*args, **kwargs)
        cache.delete(OLDER_FREE_UNTIL_KEY)

    @property
    def price_lock_words(self) -> str:
        """How long a new school's price is held, in words: "3 terms"."""
        n = self.price_hold_terms
        return f"{n} term{'' if n == 1 else 's'}"

    @classmethod
    def load(cls) -> "PioneerSettings":
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class GoLiveStatus(models.TextChoices):
    SETUP = "setup", "Setting up"
    WAITING = "waiting", "Paid: waiting for you to check"
    LIVE = "live", "Live"
    NO_PLACE = "no_place", "Paid, but no place left: refund due"
    REFUNDED = "refunded", "Refunded"
    #: Was live; its pass ran out. Keeps its place, and renews through the same
    #: plan picker (``apps.founding.passes``).
    LAPSED = "lapsed", "Pass ended: renew to unlock"


class PassKind(models.TextChoices):
    WEEK = "week", "Week"
    MONTH = "month", "Month"
    TERM = "term", "Term"
    THREE_TERMS = "three_terms", "Three terms"


class GoLive(models.Model):
    """A school that started setup itself, and its way to going live.

    Made when the school starts setup (sign-up with Start setup open). The Go
    live screen prices it from what it imported, the owner picks a pass, and a
    matched bank alert for that pass takes a founding place and makes the school live. This is the
    new way's approval: no person, unless the match is uncertain.
    """

    school = models.OneToOneField("schools.School", on_delete=models.CASCADE, related_name="go_live")
    status = models.CharField(max_length=10, choices=GoLiveStatus.choices, default=GoLiveStatus.SETUP, db_index=True)
    #: The "I'll give feedback and a testimonial" box, ticked at Start setup.
    agreed_at = models.DateTimeField("agreed to give feedback", null=True, blank=True)
    first_import_at = models.DateTimeField(null=True, blank=True)
    #: From the sign-up form, as the Founding School Cohort application asks.
    collects_fees = models.CharField("collects fees by", max_length=12, choices=CollectsFees.choices, blank=True)
    biggest_problem = models.TextField("biggest problem with fees", blank=True)
    #: Asked on the Go live screen: the bank-alert reader matches the payment
    #: by the payer's name. Blank means the school's and owner's names are tried.
    paying_account_name = models.CharField("name on the account you'll pay from", max_length=160, blank=True)

    #: The price, worked out on the Go live screen from what was imported.
    students = models.PositiveIntegerField(default=0)
    fees_per_term = models.PositiveBigIntegerField("fees per term (₦)", default=0)
    tier = models.PositiveSmallIntegerField(null=True, blank=True)
    term_price = models.PositiveIntegerField("price per term (₦)", null=True, blank=True)
    priced_at = models.DateTimeField("first saw its price", null=True, blank=True)
    #: The pass the owner picked, and its price: the amount a bank alert must match.
    pass_kind = models.CharField("pass", max_length=12, choices=PassKind.choices, blank=True)
    amount_due = models.PositiveIntegerField("amount due (₦)", null=True, blank=True)
    price_valid_until = models.DateTimeField(null=True, blank=True)

    #: What it was promised when it went live; later setting changes don't touch it.
    price_hold_terms = models.PositiveSmallIntegerField(null=True, blank=True)
    increase_cap_percent = models.PositiveSmallIntegerField(null=True, blank=True)

    paid_at = models.DateTimeField(null=True, blank=True)
    live_at = models.DateTimeField(null=True, blank=True)
    refunded_at = models.DateTimeField(null=True, blank=True)
    admin_note = models.TextField("notes", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "go-live"
        verbose_name_plural = "go-lives (Start setup)"

    def __str__(self) -> str:
        return f"{self.school.name} · {self.get_status_display()}"

    def add_note(self, text: str, when=None) -> None:
        from django.utils import timezone

        when = timezone.localtime(when or timezone.now())
        self.admin_note = f"{self.admin_note}\n[{when:%Y-%m-%d %H:%M}] {text}".strip()

    #: Set when the school first goes live: the end of its third term. Passes
    #: bought before then get the founding discount.
    founding_until = models.DateTimeField("founding price until", null=True, blank=True)
    #: Made for a school that was on SchoolCord before passes. It needs no
    #: founding place: it was here first.
    joined_before_passes = models.BooleanField(default=False)
    #: The full price of the picked pass, before any founding discount.
    full_price = models.PositiveIntegerField("full price (₦)", null=True, blank=True)

    @property
    def due(self) -> int | None:
        """What the school transfers to go live: the price of the pass it picked."""
        return self.amount_due

    @property
    def payer_names(self) -> list[str]:
        """Names the payment could arrive under: the name the owner gave on the
        Go live screen, the school's own account, the school, and its owner."""
        from django.contrib.auth import get_user_model

        from apps.core.roles import Role

        school = self.school
        names = [self.paying_account_name, school.bank_account_name, school.name]
        owner = get_user_model().objects.filter(school=school, role=Role.SCHOOL_OWNER).order_by("pk").first()
        if owner is not None:
            names.append(owner.get_full_name())
        seen, out = set(), []
        for name in names:
            key = " ".join((name or "").split()).upper()
            if key and key not in seen:
                seen.add(key)
                out.append(name)
        return out


class AlertStatus(models.TextChoices):
    NEW = "new", "Not matched yet"
    UNREADABLE = "unreadable", "Couldn't read it"
    MATCHED = "matched", "Matched: paid"
    NEAR = "near", "Near match: waiting for you"
    CONFIRMED = "confirmed", "Near match: you confirmed"
    REJECTED = "rejected", "Near match: you rejected"
    UNMATCHED = "unmatched", "No application matched"


class BankAlert(models.Model):
    """One credit alert, read from a forwarded bank email or pasted in the admin.

    ``fingerprint`` is unique, so the same alert read twice (a second forward,
    a re-run of the reader) is only ever counted once.
    """

    fingerprint = models.CharField(max_length=64, unique=True, editable=False)
    raw_text = models.TextField("alert text")
    amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    sender_name = models.CharField(max_length=200, blank=True)
    occurred_at = models.DateTimeField("time of the payment", null=True, blank=True)
    #: False when the alert gave a date but no time of day.
    has_time = models.BooleanField(default=True)
    status = models.CharField(max_length=12, choices=AlertStatus.choices, default=AlertStatus.NEW, db_index=True)
    application = models.ForeignKey(
        PioneerApplication, null=True, blank=True, on_delete=models.SET_NULL, related_name="bank_alerts",
        help_text="The application this payment was matched to.",
    )
    go_live = models.ForeignKey(
        GoLive, null=True, blank=True, on_delete=models.SET_NULL, related_name="bank_alerts",
        help_text="The Start setup school this payment was matched to.",
    )
    #: The best name score against the applications considered, for checking by eye.
    best_score = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.amount or '?'} from {self.sender_name or '?'}"


class EventKind(models.TextChoices):
    FORM_VIEW = "form_view", "Form viewed"
    SUBMIT = "submit", "Application submitted"
    PRICING_VIEW = "pricing_view", "Pricing page viewed"
    SETUP_STARTED = "setup_started", "Setup started"
    IMPORT_DONE = "import_done", "First import done"
    GO_LIVE_VIEWED = "go_live_viewed", "Go live screen viewed"
    DEPOSIT_PAID = "deposit_paid", "Go-live payment matched"
    WAITLIST_JOINED = "waitlist_joined", "Joined the waitlist"


class FoundingEvent(models.Model):
    """One page view or submission, for basic counts. No IP, cookie or visitor id."""

    kind = models.CharField(max_length=16, choices=EventKind.choices, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "page view or submission"
        verbose_name_plural = "page views and submissions"

    def __str__(self) -> str:
        return self.get_kind_display()
