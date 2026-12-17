"""What staff did offline, as it reached the server, and what needed a second look.

``SyncAction`` is the idempotency record. Each change made on a device carries a
UUID the device made up; the first time the server applies it, the row is stored
with what it created. Sent again (a retry after a dropped connection, a second
tab, background sync racing the "Sync now" button), the stored result is returned
and nothing is created twice.

``SyncConflict`` is what the school admin reviews: an offline edit that met a
newer change on the server, or a change the server refused because a term had
moved on or a record was gone.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from apps.core.models import TenantScopedModel


class ActionStatus(models.TextChoices):
    APPLIED = "applied", "Applied"
    REJECTED = "rejected", "Rejected"


class SyncAction(TenantScopedModel):
    client_id = models.UUIDField("action id", unique=True, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+",
    )
    device_id = models.CharField(max_length=64, blank=True)
    kind = models.CharField(max_length=32)
    payload = models.JSONField(default=dict)
    #: When the device says it was done. The device's clock, so only a guide.
    client_created_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=ActionStatus.choices)
    message = models.CharField(max_length=500, blank=True)
    #: What it created: ids, receipt numbers, the record's new version.
    result = models.JSONField(default=dict, blank=True)
    attempts = models.PositiveSmallIntegerField(default=1)

    class Meta(TenantScopedModel.Meta):
        abstract = False
        ordering = ["-created_at"]
        verbose_name = "offline change"

    def __str__(self) -> str:
        return f"{self.kind} {self.client_id} ({self.status})"


class ConflictKind(models.TextChoices):
    FIELD = "field", "Edited in two places"
    TERM_CHANGED = "term_changed", "Term moved on"
    TERM_CLOSED = "term_closed", "Term closed"
    GONE = "gone", "Record deleted"


class SyncConflict(TenantScopedModel):
    action = models.ForeignKey(SyncAction, null=True, blank=True, on_delete=models.SET_NULL, related_name="conflicts")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+",
        help_text="Who made the offline change.",
    )
    kind = models.CharField(max_length=16, choices=ConflictKind.choices)
    target_type = models.CharField(max_length=60)
    target_id = models.CharField(max_length=40, blank=True)
    target_label = models.CharField(max_length=160, blank=True)
    field = models.CharField(max_length=60, blank=True)
    offline_value = models.CharField(max_length=500, blank=True)
    server_value = models.CharField(max_length=500, blank=True)
    #: Which value the record kept: "offline" or "server".
    kept = models.CharField(max_length=10, blank=True)
    message = models.CharField(max_length=500)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )

    class Meta(TenantScopedModel.Meta):
        abstract = False
        ordering = ["reviewed_at", "-created_at"]
        verbose_name = "offline conflict"

    def __str__(self) -> str:
        return self.message
