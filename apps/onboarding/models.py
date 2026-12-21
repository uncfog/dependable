"""A school's existing records on their way in, and a record of what they became.

Staged in tables rather than the session because review can take days and span six
sheets. Rows hold personal data, so ``purge_import_files`` empties them once an import
has been finished for a while. What was imported stays, with its link to the batch.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.urls import reverse

from apps.core.models import TimeStampedModel
from apps.core.tenancy import TenantManager, TenantQuerySet, UnscopedManager


class SchoolWideQuerySet(TenantQuerySet):
    tenant_school_field = "school_id"
    tenant_branch_field = None


class SchoolWideManager(TenantManager.from_queryset(SchoolWideQuerySet)):
    """Auto-scoped to the caller's school."""


class SchoolWideUnscopedManager(UnscopedManager.from_queryset(SchoolWideQuerySet)):
    """Every row, regardless of caller."""


class BatchStatus(models.TextChoices):
    DRAFT = "draft", "Waiting for review"
    COMMITTING = "committing", "Importing"
    COMMITTED = "committed", "Imported"
    UNDOING = "undoing", "Undoing"
    UNDONE = "undone", "Undone"


def batch_upload_to(instance: "ImportBatch", filename: str) -> str:
    return f"imports/{instance.school_id}/{instance.file_hash}.xlsx"


class ImportBatch(TimeStampedModel):
    school = models.ForeignKey(
        "schools.School", on_delete=models.CASCADE, related_name="import_batches"
    )
    status = models.CharField(
        max_length=20, choices=BatchStatus.choices, default=BatchStatus.DRAFT
    )
    filename = models.CharField(max_length=200)
    #: Made from notebook photos: a class register rarely has the parents' details,
    #: so a child may go in without them.
    from_notebook = models.BooleanField(default=False)
    file = models.FileField(upload_to=batch_upload_to, blank=True)
    file_hash = models.CharField(max_length=64, db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="import_batches_created",
    )
    committed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="import_batches_committed",
    )
    committed_at = models.DateTimeField(null=True, blank=True)
    undone_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="import_batches_undone",
    )
    undone_at = models.DateTimeField(null=True, blank=True)
    undo_reason = models.CharField(max_length=250, blank=True)
    #: Held by whichever request is writing, so a second press can't write it twice.
    busy_until = models.DateTimeField(null=True, blank=True)
    #: Reasons a child stayed on the roll after an undo, for the person who pressed it.
    undo_notes = models.JSONField(default=list, blank=True)

    objects = SchoolWideManager()
    all_objects = SchoolWideUnscopedManager()

    class Meta:
        ordering = ["-created_at", "-id"]
        base_manager_name = "all_objects"
        default_manager_name = "objects"
        verbose_name_plural = "import batches"

    def __str__(self) -> str:
        return self.filename

    def get_absolute_url(self) -> str:
        return reverse("onboarding:detail", args=[self.pk])


class RowStatus(models.TextChoices):
    READY = "ready", "Will be imported"
    MATCHED = "matched", "Already here"
    REVIEW = "review", "Needs a decision"
    SKIP = "skip", "Left out"
    PROBLEM = "problem", "Can't be imported"
    DONE = "done", "Imported"
    FAILED = "failed", "Failed"


class ImportRow(models.Model):
    """One row of one sheet. Always reached through its batch, which carries the school."""

    batch = models.ForeignKey(ImportBatch, on_delete=models.CASCADE, related_name="rows")
    sheet = models.CharField(max_length=20)
    number = models.PositiveIntegerField()
    raw = models.JSONField(default=dict, blank=True)
    label = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=20, choices=RowStatus.choices, default=RowStatus.READY)
    messages = models.JSONField(default=list, blank=True)
    #: The answers a reviewer may give, and the question's identity across uploads.
    options = models.JSONField(default=list, blank=True)
    signature = models.CharField(max_length=200, blank=True)
    decision = models.CharField(max_length=20, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+",
    )

    class Meta:
        ordering = ["id"]
        indexes = [models.Index(fields=["batch", "sheet", "status"])]

    def __str__(self) -> str:
        return f"{self.sheet} row {self.number}"


class ImportRecord(models.Model):
    """Something an import created, so it can be taken back."""

    batch = models.ForeignKey(ImportBatch, on_delete=models.CASCADE, related_name="records")
    model = models.CharField(max_length=60)
    object_id = models.PositiveBigIntegerField()
    undone = models.BooleanField(default=False)

    class Meta:
        ordering = ["id"]
        indexes = [models.Index(fields=["batch", "undone"])]

    def __str__(self) -> str:
        return f"{self.model} {self.object_id}"


class MatchDecision(TimeStampedModel):
    """An answer to "are these the same?", so nobody is asked it twice."""

    school = models.ForeignKey(
        "schools.School", on_delete=models.CASCADE, related_name="match_decisions"
    )
    signature = models.CharField(max_length=200)
    decision = models.CharField(max_length=20)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+",
    )

    objects = SchoolWideManager()
    all_objects = SchoolWideUnscopedManager()

    class Meta:
        base_manager_name = "all_objects"
        default_manager_name = "objects"
        constraints = [
            models.UniqueConstraint(
                fields=["school", "signature"], name="one_decision_per_question"
            )
        ]

    def __str__(self) -> str:
        return f"{self.signature}: {self.decision}"


# ---------------------------------------------------------------------------
# Snap your notebook, and Do it for us
# ---------------------------------------------------------------------------


class HelpKind(models.TextChoices):
    SNAP = "snap", "Snap your notebook"
    ASSISTED = "assisted", "Do it for us"


class HelpStatus(models.TextChoices):
    READING = "reading", "Reading your pages"
    WITH_TEAM = "with_team", "With the SchoolCord team"
    READY = "ready", "Ready for you to check"
    CLOSED = "closed", "Closed"


def help_upload_to(instance: "MigrationFile", filename: str) -> str:
    import os
    import uuid

    ext = os.path.splitext(filename)[1].lower()[:8]
    return f"migration/{instance.request.school_id}/{instance.request_id}/{uuid.uuid4().hex}{ext}"


class MigrationRequest(TimeStampedModel):
    """A school's records sent as photos or files, for the AI or the team to type in.

    Either way the result is an ordinary :class:`ImportBatch` the school checks
    and imports itself. Nothing is added to the school without that.
    """

    school = models.ForeignKey(
        "schools.School", on_delete=models.CASCADE, related_name="migration_requests"
    )
    kind = models.CharField(max_length=10, choices=HelpKind.choices)
    status = models.CharField(max_length=12, choices=HelpStatus.choices)
    #: Which campus the pages are for, at a school with more than one.
    branch = models.ForeignKey(
        "schools.Branch", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    #: The class the pages are a register of, if the school said. A pupil the
    #: pages give no class for is put here, and billed its fees.
    school_class = models.ForeignKey(
        "academics.Class", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    contact_phone = models.CharField(max_length=20, blank=True)
    note = models.TextField(blank=True, max_length=2000)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="migration_requests",
    )
    #: The workbook made from the pages, waiting for the school to check.
    batch = models.ForeignKey(
        ImportBatch, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    #: Why the AI handed the pages to the team, in a sentence for the team.
    reader_note = models.CharField(max_length=300, blank=True)
    #: Held while a page is being read, so two requests don't read it twice.
    busy_until = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    objects = SchoolWideManager()
    all_objects = SchoolWideUnscopedManager()

    class Meta:
        ordering = ["-created_at", "-id"]
        base_manager_name = "all_objects"
        default_manager_name = "objects"

    def __str__(self) -> str:
        return f"{self.get_kind_display()} for {self.school}"

    def get_absolute_url(self) -> str:
        return reverse("onboarding:help_detail", args=[self.pk])


class MigrationFile(models.Model):
    """One photo or file sent with a request. Reached only through its request."""

    request = models.ForeignKey(MigrationRequest, on_delete=models.CASCADE, related_name="files")
    file = models.FileField(upload_to=help_upload_to, blank=True)
    name = models.CharField(max_length=200)
    size = models.PositiveIntegerField(default=0)
    content_type = models.CharField(max_length=100, blank=True)
    #: What the AI read from it: a list of children, or empty.
    rows = models.JSONField(default=list, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)
    read_error = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["id"]

    def __str__(self) -> str:
        return self.name

    @property
    def is_image(self) -> bool:
        return self.content_type.startswith("image/")

    @property
    def is_readable(self) -> bool:
        """A page the AI can read: a photo or a PDF."""
        return self.is_image or self.content_type == "application/pdf"
