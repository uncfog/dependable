"""Marks from a spreadsheet or a photo of a score sheet.

Nothing is saved from here. What is read becomes a :class:`ScoreUpload`, whose
rows fill the subject's score sheet; the teacher checks every mark there and
saves, exactly as if they had typed them. So the same rules (a mark between 0 and
the column's maximum, whole or half marks) catch anything misread.

* **Spreadsheet** (.xlsx or .csv): read at once. The template from
  :func:`template_workbook` has a row per child and a column per score column,
  but any sheet with a Name (or Admission no.) column and the score columns,
  in the school's order, will do.
* **Photo**: sent to Anthropic's Claude, as "Snap your notebook" does
  (apps/onboarding/reader.py), on a background thread. Only with
  ``ANTHROPIC_API_KEY`` set; without it the photo option is not offered.

Rows are matched to the class by admission number, then by name. A row that
matches nobody, or more than one child, is listed for the teacher, not guessed.
"""

from __future__ import annotations

import base64
import csv
import io
import json
import logging
import re
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import ScoreUpload, UploadStatus

log = logging.getLogger(__name__)

SPREADSHEET_TYPES = {
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".csv": "text/csv",
}
PHOTO_TYPES = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
    ".heic": "image/heic", ".heif": "image/heif", ".pdf": "application/pdf",
}
MAX_BYTES = 15 * 1024 * 1024
#: A sheet with more rows than this is not one class's marks.
MAX_ROWS = 400
HOLD = timedelta(minutes=4)


class UploadError(Exception):
    """A file that could not be used, in a sentence for the teacher."""


# ===========================================================================
# Matching rows to the class
# ===========================================================================


def _words(text) -> list[str]:
    return re.findall(r"[a-z]+", str(text or "").lower())


def _norm_number(value) -> str:
    return re.sub(r"\s+", "", str(value or "")).lower()


def match(name: str, admission: str, students) -> int | None:
    """The one child in ``students`` this row is, or ``None``."""
    number = _norm_number(admission)
    if number:
        found = [s for s in students if _norm_number(s.admission_number) == number]
        if len(found) == 1:
            return found[0].pk
    words = set(_words(name))
    if not words:
        return None
    found = []
    for student in students:
        first, last = set(_words(student.first_name)), set(_words(student.last_name))
        if first and last and first | last <= words:
            found.append(student)
    if len(found) != 1:
        # "Ada" alone, or two children called Ada: only a full name will do.
        return None
    return found[0].pk


def rows_from(read: list[dict], students) -> list[dict]:
    """Read rows (name, admission number, marks) matched to the class, once each."""
    used: set[int] = set()
    rows = []
    for item in read:
        pk = match(item.get("name", ""), item.get("admission_number", ""), students)
        if pk in used:
            pk = None  # the same child twice: keep the first, list the second
        if pk:
            used.add(pk)
        rows.append({
            "student": pk,
            "name": (item.get("name") or item.get("admission_number") or "").strip()[:120],
            "marks": item["marks"],
            "unsure": bool(item.get("unsure")),
        })
    return rows


def _cell(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    return text[:8] or None


# ===========================================================================
# Spreadsheets
# ===========================================================================


def column_heading(column) -> str:
    return f"{column['label']} ({column['max']})"


def template_workbook(sheet, group, subject) -> bytes:
    """The class's children, with a column for each score column to fill in."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    book = Workbook()
    page = book.active
    page.title = subject.name[:31] or "Marks"
    page.append(["Admission no.", "Name", *[column_heading(c) for c in group.columns]])
    for cell in page[1]:
        cell.font = Font(bold=True)
    for card in sheet.cards:
        line = next((l for l in card.lines if l.subject.pk == subject.pk), None)
        marks = [float(m) if m is not None else None for m in (line.marks if line else [])]
        marks = [int(m) if m is not None and m.is_integer() else m for m in marks]
        page.append([card.student.admission_number, card.student.full_name,
                     *(marks or [None] * len(group.columns))])
    page.column_dimensions["A"].width = 16
    page.column_dimensions["B"].width = 30
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _table(content: bytes, ext: str) -> list[list]:
    if ext == ".csv":
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("latin-1")
        return [row for row in csv.reader(io.StringIO(text))]
    from openpyxl import load_workbook

    try:
        book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:  # openpyxl raises several kinds for a bad file
        raise UploadError("That file could not be opened as a spreadsheet.") from exc
    page = book.worksheets[0]
    return [list(row) for row in page.iter_rows(values_only=True)]


def _header_index(table) -> int:
    for index, row in enumerate(table[:15]):
        words = " ".join(str(c or "").lower() for c in row)
        if "name" in words or "admission" in words or "adm" in words:
            return index
    raise UploadError(
        "No heading row was found. The sheet needs a Name (or Admission no.) column, "
        "like the template."
    )


def read_spreadsheet(content: bytes, ext: str, columns: list[dict]) -> list[dict]:
    """Rows of ``{"name", "admission_number", "marks"}`` from a spreadsheet."""
    table = [row for row in _table(content, ext) if any(c not in (None, "") for c in row)]
    if not table:
        raise UploadError("The spreadsheet is empty.")
    head_at = _header_index(table)
    head = [str(c or "").strip().lower() for c in table[head_at]]
    name_col = next((i for i, h in enumerate(head) if "name" in h), None)
    number_col = next((i for i, h in enumerate(head) if "adm" in h or h in ("no", "no.", "number")), None)
    found = []
    taken = {name_col, number_col}
    for column in columns:
        label = column["label"].strip().lower()
        at = next((i for i, h in enumerate(head) if i not in taken and h.startswith(label)), None)
        found.append(at)
        taken.add(at)
    if any(at is None for at in found):
        # Headings that don't name the columns: take the columns after the names,
        # in the school's order.
        start = max(i for i in (name_col, number_col) if i is not None) + 1
        found = list(range(start, start + len(columns)))
    body = table[head_at + 1:]
    if len(body) > MAX_ROWS:
        raise UploadError(f"The sheet has {len(body)} rows. Send one class's marks at a time.")
    rows = []
    for row in body:
        def get(i):
            return row[i] if i is not None and i < len(row) else None
        name = str(get(name_col) or "").strip()
        number = str(get(number_col) or "").strip()
        if not name and not number:
            continue
        rows.append({"name": name, "admission_number": number,
                     "marks": [_cell(get(i)) for i in found]})
    if not rows:
        raise UploadError("No children were found under the heading row.")
    return rows


# ===========================================================================
# Photos
# ===========================================================================

SYSTEM = """You copy marks from a photo of a Nigerian school teacher's score sheet,
usually handwritten: one subject, one class, a row per pupil and a column per test
or exam.

For every pupil row on the page, return:
- name: the pupil's name as written. If it is clearly one of the pupils listed
  below, use that exact spelling.
- admission_number: only if the row shows one, otherwise "".
- marks: one entry per score column listed below, in that order, digits only
  (a half mark as "7.5"). "" where the box is empty, absent or unreadable.
- hard_to_read: true if you were unsure of the name or any mark in this row.

Rules:
- Copy, never guess or calculate. Do not fill a box from a total.
- Skip crossed-out rows, totals and averages columns, and header rows.
- If the page has no marks on it, return no rows and say what it is in page_note.
"""

SCHEMA = {
    "type": "object",
    "properties": {
        "rows": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "admission_number": {"type": "string"},
                    "marks": {"type": "array", "items": {"type": "string"}},
                    "hard_to_read": {"type": "boolean"},
                },
                "required": ["name", "admission_number", "marks", "hard_to_read"],
                "additionalProperties": False,
            },
        },
        "page_note": {"type": "string"},
    },
    "required": ["rows", "page_note"],
    "additionalProperties": False,
}


def photos_on() -> bool:
    return bool(settings.ANTHROPIC_API_KEY)


def start(upload: ScoreUpload) -> None:
    """Read the photo in the background, unless a reader already holds it."""
    from apps.onboarding import reader

    if upload.status == UploadStatus.READING and not (
        upload.busy_until and upload.busy_until > timezone.now()
    ):
        reader._run(read_photo, upload.pk)


def _claim(pk) -> bool:
    now = timezone.now()
    with transaction.atomic():
        upload = ScoreUpload.all_objects.select_for_update().filter(pk=pk).first()
        if upload is None or upload.status != UploadStatus.READING:
            return False
        if upload.busy_until and upload.busy_until > now:
            return False
        upload.busy_until = now + HOLD
        upload.save(update_fields=["busy_until", "updated_at"])
    return True


def read_photo(pk: int) -> None:
    if not _claim(pk):
        return
    from apps.academics.models import Subject

    from . import cards

    upload = ScoreUpload.all_objects.select_related("school_class", "term", "subject").get(pk=pk)
    try:
        sheet = cards.class_cards(upload.school_class, upload.term, year=False)
        group = sheet.marking.group_for(Subject.all_objects.get(pk=upload.subject_id))
        columns = group.columns if group else []
        students = [c.student for c in sheet.cards]
        try:
            media_type, data = _prepared(upload)
            read, note = _ask(media_type, data, columns, students)
        except UploadError as problem:
            upload.status = UploadStatus.FAILED
            upload.note = str(problem)[:300]
            upload.save(update_fields=["status", "note", "updated_at"])
            return
        read = [{**r, "marks": (r["marks"] + [None] * len(columns))[:len(columns)]} for r in read]
        upload.rows = rows_from(read, students)
        upload.status = UploadStatus.READY if upload.rows else UploadStatus.FAILED
        upload.note = (note or "No marks could be read from the photo.")[:300] if not upload.rows else ""
        upload.save(update_fields=["rows", "status", "note", "updated_at"])
    finally:
        ScoreUpload.all_objects.filter(pk=pk).update(busy_until=None)


def _prepared(upload: ScoreUpload) -> tuple[str, bytes]:
    from apps.onboarding.reader import MAX_SIDE, _open_heic

    with upload.file.open("rb") as handle:
        content = handle.read()
    if upload.content_type == "application/pdf":
        return "application/pdf", content
    from PIL import Image, ImageOps, UnidentifiedImageError

    _open_heic()
    try:
        image = Image.open(io.BytesIO(content))
        image = ImageOps.exif_transpose(image).convert("RGB")
    except (UnidentifiedImageError, OSError) as exc:
        raise UploadError("This photo could not be opened. Try taking it again.") from exc
    image.thumbnail((MAX_SIDE, MAX_SIDE))
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=85)
    return "image/jpeg", out.getvalue()


def _ask(media_type: str, data: bytes, columns, students) -> tuple[list[dict], str]:
    import anthropic

    from apps.onboarding.reader import REQUEST_TIMEOUT

    client = anthropic.Anthropic(
        api_key=settings.ANTHROPIC_API_KEY, timeout=REQUEST_TIMEOUT, max_retries=2
    )
    block_type = "document" if media_type == "application/pdf" else "image"
    listed_columns = "\n".join(f"{i + 1}. {c['label']} (out of {c['max']})" for i, c in enumerate(columns))
    listed_pupils = "\n".join(
        f"- {s.last_name} {s.first_name}" + (f" ({s.admission_number})" if s.admission_number else "")
        for s in students
    ) or "(none listed)"
    try:
        response = client.messages.create(
            model=settings.NOTEBOOK_READER_MODEL,
            max_tokens=8000,
            system=SYSTEM,
            output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{
                "role": "user",
                "content": [
                    {"type": block_type, "source": {
                        "type": "base64", "media_type": media_type,
                        "data": base64.standard_b64encode(data).decode("ascii"),
                    }},
                    {"type": "text", "text": (
                        f"Score columns, in order:\n{listed_columns}\n\n"
                        f"Pupils in the class (surname first):\n{listed_pupils}"
                    )},
                ],
            }],
        )
    except anthropic.APIStatusError as exc:
        log.warning("Score sheet reading failed: %s", exc.status_code)
        raise UploadError("The photo could not be read just now. Try again, or type the marks in.") from exc
    except anthropic.APIConnectionError as exc:
        raise UploadError("The photo could not be read just now. Try again, or type the marks in.") from exc
    if response.stop_reason in ("refusal", "max_tokens"):
        raise UploadError("The photo could not be read. Try a clearer photo of one page.")
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        answer = json.loads(text)
    except ValueError as exc:
        raise UploadError("The photo could not be read. Try again, or type the marks in.") from exc
    rows = []
    for row in answer.get("rows") or []:
        if not (row.get("name") or row.get("admission_number")):
            continue
        rows.append({
            "name": str(row.get("name") or ""),
            "admission_number": str(row.get("admission_number") or ""),
            "marks": [_cell(m) for m in (row.get("marks") or [])],
            "unsure": bool(row.get("hard_to_read")),
        })
    return rows, str(answer.get("page_note") or "")
