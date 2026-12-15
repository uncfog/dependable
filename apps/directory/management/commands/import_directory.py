"""Bring schools into the directory from a CSV.

    python manage.py import_directory schools.csv --source "Delta SUBEB list" --source-date 2026-11-01
    python manage.py import_directory schools.csv ... --commit

A dry run unless ``--commit`` is given: it reports what would be added and saves
nothing. Only ``name``, ``town`` and ``state`` (and optionally ``source`` and
``source_date``) are read. Any other column, phone, email, address, a head
teacher's name, is never read, so no contact detail can reach the database.

A row whose name and state match one already in the directory, or one earlier in
the file, is skipped (case and spacing ignored).
"""

from __future__ import annotations

import csv
import datetime

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.directory.models import DirectorySchool
from apps.directory.services import dedupe_key, unique_slug

#: The only columns read. Everything else in the file is ignored.
COLUMNS = ("name", "town", "state", "source", "source_date")


def _date(value: str):
    value = (value or "").strip()
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        raise CommandError(f"Not a date (use YYYY-MM-DD): {value!r}")


def _clean(value, length: int) -> str:
    return " ".join((value or "").split())[:length]


class Command(BaseCommand):
    help = "Import schools into the parent app's directory from a CSV. Dry run unless --commit."

    def add_arguments(self, parser):
        parser.add_argument("csv_path")
        parser.add_argument("--source", default="", help="Where the list came from.")
        parser.add_argument("--source-date", default="", help="When the list was published (YYYY-MM-DD).")
        parser.add_argument("--commit", action="store_true", help="Save. Without it nothing is written.")

    def handle(self, *args, csv_path, source, source_date, commit, **options):
        default_date = _date(source_date)
        try:
            handle = open(csv_path, newline="", encoding="utf-8-sig")
        except OSError as exc:
            raise CommandError(f"Cannot open {csv_path}: {exc}")
        with handle:
            reader = csv.DictReader(handle)
            headers = {(h or "").strip().lower(): h for h in (reader.fieldnames or [])}
            if "name" not in headers:
                raise CommandError("The CSV needs a 'name' column.")
            ignored = sorted(h for h in headers if h not in COLUMNS)
            rows = []
            for raw in reader:
                # Read only the known columns, by name; the rest never leaves the file.
                row = {col: (raw.get(headers[col]) or "") for col in COLUMNS if col in headers}
                rows.append(row)

        seen = {
            dedupe_key(name, state)
            for name, state in DirectorySchool.objects.values_list("name", "state")
        }
        taken: set[str] = set()
        to_add, duplicates, blank = [], 0, 0
        for row in rows:
            name = _clean(row.get("name"), 200)
            if not name:
                blank += 1
                continue
            town = _clean(row.get("town"), 120)
            state = _clean(row.get("state"), 60)
            key = dedupe_key(name, state)
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
            to_add.append(DirectorySchool(
                name=name, town=town, state=state,
                slug=unique_slug(name, f"{town} {state}", taken),
                source=_clean(row.get("source"), 200) or source[:200],
                source_date=_date(row.get("source_date", "")) or default_date,
            ))

        if ignored:
            self.stdout.write(f"Ignored columns: {', '.join(ignored)}")
        self.stdout.write(
            f"{len(to_add)} to add, {duplicates} already listed or repeated, {blank} without a name."
        )
        if not commit:
            for school in to_add[:20]:
                self.stdout.write(f"  + {school.name}" + (f" ({school.place})" if school.place else ""))
            self.stdout.write("Dry run: nothing saved. Run again with --commit to save.")
            return
        with transaction.atomic():
            DirectorySchool.objects.bulk_create(to_add)
        self.stdout.write(self.style.SUCCESS(f"Added {len(to_add)} schools to the directory."))
