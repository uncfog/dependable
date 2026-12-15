"""What visitors to the landing page tell us.

Kept apart on purpose (the owner's copy): the chat widget is a conversation we
follow up, so it keeps a way to reach the person; the "Where did you hear about
SchoolCord?" question is a one-tap signal, so it keeps nothing that names anyone. The
quick poll left the landing page; its answers are kept and still counted.

Neither belongs to a school. A visitor is not signed in and may not be on SchoolCord
at all, so these are plain models, read only by the platform owner.
"""

from __future__ import annotations

from django.db import models


class Who(models.TextChoices):
    PARENT = "parent", "Parent"
    BURSAR = "bursar", "Bursar"
    OWNER = "owner", "School owner"
    STAFF = "staff", "Staff"


class Need(models.TextChoices):
    PAY_FEES = "pay_fees", "Pay fees"
    SET_UP = "set_up", "Set up my school"
    QUESTION = "question", "Ask a question"


class ReachBy(models.TextChoices):
    WHATSAPP = "whatsapp", "WhatsApp"
    PHONE = "phone", "Phone"
    EMAIL = "email", "Email"


class Reason(models.TextChoices):
    PAYMENTS = "payments", "Parent payments"
    RECORDS = "records", "Easier records"
    SET_UP = "set_up", "Setting up a school"


class HeardFrom(models.TextChoices):
    WHATSAPP = "whatsapp", "WhatsApp"
    FACEBOOK = "facebook", "Facebook"
    INSTAGRAM = "instagram", "Instagram"
    FRIEND = "friend", "A friend or parent"
    SCHOOL = "school", "Another school"
    GOOGLE = "google", "Google search"
    OTHER = "other", "Other"


class ChatEnquiry(models.Model):
    """One conversation from the chat widget, answered in order."""

    who = models.CharField(max_length=12, choices=Who.choices)
    school = models.CharField("school name and location", max_length=200)
    need = models.CharField(max_length=12, choices=Need.choices)
    question = models.TextField(blank=True, max_length=1000)
    reach_by = models.CharField(max_length=12, choices=ReachBy.choices)
    contact = models.CharField("number or email", max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)
    handled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "chat enquiry"
        verbose_name_plural = "chat enquiries"

    def __str__(self) -> str:
        return f"{self.get_who_display()} · {self.school}"


class PollResponse(models.Model):
    """One answer to the quick poll. Anonymous: no name, number or address."""

    who = models.CharField(max_length=12, choices=Who.choices)
    reason = models.CharField("what would make them try SchoolCord", max_length=12, choices=Reason.choices)
    comment = models.TextField(blank=True, max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.get_who_display()} · {self.get_reason_display()}"


class HeardAbout(models.Model):
    """One answer to "Where did you hear about SchoolCord?". Anonymous, one tap."""

    source = models.CharField("where they heard about SchoolCord", max_length=12, choices=HeardFrom.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "where they heard about SchoolCord"
        verbose_name_plural = "where they heard about SchoolCord"

    def __str__(self) -> str:
        return self.get_source_display()


class SchoolLead(models.Model):
    """A school owner's "Add your school" (the splash's outlined button).

    Not an account: SchoolCord calls back within a day to set the school up. Keeps
    how to reach the person, since following up is the whole point, and where they
    heard about SchoolCord, which is also counted with the anonymous answers.
    """

    school_name = models.CharField(max_length=200)
    contact_name = models.CharField("your name", max_length=160)
    phone = models.CharField("phone number", max_length=20)
    heard_from = models.CharField(
        "where they heard about SchoolCord", max_length=12, choices=HeardFrom.choices, blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    handled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "school to add"
        verbose_name_plural = "schools to add"

    def __str__(self) -> str:
        return f"{self.school_name} · {self.contact_name}"
