"""Remove uploaded workbooks and their personal data once they're no longer needed.

What was imported stays. This removes the file and the copied rows behind it, from
imports finished more than ``--days`` ago, and deletes drafts nobody came back to.

    python manage.py purge_import_files --days 30
"""

from __future__ import annotations

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from apps.onboarding.models import BatchStatus, HelpStatus, ImportBatch, MigrationFile


class Command(BaseCommand):
    help = "Remove old import files and their copied rows. Imported records are kept."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=30)

    def handle(self, *args, days, **options):
        cutoff = timezone.now() - timedelta(days=days)
        finished = ImportBatch.all_objects.filter(
            Q(status=BatchStatus.COMMITTED, committed_at__lt=cutoff)
            | Q(status=BatchStatus.UNDONE, undone_at__lt=cutoff)
        )
        cleared = 0
        for batch in finished:
            if batch.file:
                batch.file.delete(save=False)
                batch.file = ""
                batch.save(update_fields=["file", "updated_at"])
            batch.rows.update(raw={}, label="", messages=[])
            cleared += 1

        drafts = ImportBatch.all_objects.filter(status=BatchStatus.DRAFT, updated_at__lt=cutoff)
        dropped = 0
        for batch in drafts:
            if batch.file:
                batch.file.delete(save=False)
            batch.delete()
            dropped += 1
        # Photos and files sent to be typed in: removed once the request has been
        # closed, or its records imported, for the same length of time. What was
        # read from them stays only as long as the batch's own rows do.
        sent = MigrationFile.objects.filter(
            Q(request__status=HelpStatus.CLOSED, request__closed_at__lt=cutoff)
            | Q(request__batch__status=BatchStatus.COMMITTED, request__batch__committed_at__lt=cutoff)
        ).exclude(file="")
        removed = 0
        for page in sent:
            page.file.delete(save=False)
            page.file = ""
            page.rows = []
            page.save(update_fields=["file", "rows"])
            removed += 1
        self.stdout.write(
            f"Cleared {cleared} finished import(s), removed {dropped} old draft(s), "
            f"and {removed} sent file(s)."
        )
