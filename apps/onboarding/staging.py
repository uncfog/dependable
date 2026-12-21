"""Turn a workbook into a batch waiting for review. Shared by every way records come in."""

from __future__ import annotations

import hashlib
from io import BytesIO

from django.core.files.base import ContentFile
from django.db import transaction

from apps.core.spreadsheets import csv_to_workbook, is_csv, read_named_sheets

from . import engine
from .models import ImportBatch, ImportRow
from .sheets import ALL_SHEETS, BY_NAME, KEYS, STUDENTS

_KEY_FOR = {sheet.name: key for key, sheet in KEYS.items()}


def as_workbook(name: str, content: bytes) -> bytes:
    """The upload as ``.xlsx`` bytes. A CSV is read as the Students sheet."""
    if is_csv(name):
        return csv_to_workbook(content, STUDENTS.name).getvalue()
    return content


def parse(content: bytes):
    """Every onboarding sheet the workbook has. Raises WorkbookError."""
    return read_named_sheets(BytesIO(content), ALL_SHEETS)


def stage(school, user, name, content, parsed, *, from_notebook=False) -> ImportBatch:
    """Save the workbook and its rows as a draft batch, and judge every row."""
    digest = hashlib.sha256(content).hexdigest()
    with transaction.atomic():
        batch = ImportBatch(
            school=school, created_by=user, filename=name[:200], file_hash=digest,
            from_notebook=from_notebook,
        )
        batch.file.save(f"{digest}.xlsx", ContentFile(content), save=False)
        batch.save()
        ImportRow.objects.bulk_create(
            [
                ImportRow(
                    batch=batch, sheet=_KEY_FOR[sheet_name], number=row.number, raw=row.values,
                    label=BY_NAME[sheet_name].describe(row.values)[:200],
                )
                for sheet_name, sheet in parsed.items()
                for row in sheet.rows
            ],
            batch_size=500,
        )
        engine.judge(batch)
    return batch
