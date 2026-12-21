"""Snap your notebook: photos of a school's register read into rows it then checks.

Each photo is sent to Anthropic's Claude, which copies out the children it can
see: name, class, parent, phone, and what is owed. Nothing is added to the
school from here. The rows become an ordinary workbook, staged as a draft
:class:`ImportBatch`, and the school checks every row on the review screen
before anything is imported.

Without ``ANTHROPIC_API_KEY`` nothing is sent anywhere: the request goes to the
SchoolCord team, who type the pages in and upload the finished workbook from
their own screen (``platform_views``). A page the AI cannot read goes the same
way.

Reading runs on a background thread, one page at a time, so a school with forty
photos is not waiting on one web request. The request's page polls; if the
server restarted mid-way, the next poll picks up where it stopped (pages already
read are kept).
"""

from __future__ import annotations

import base64
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO

from django.conf import settings
from django.db import close_old_connections, transaction
from django.urls import reverse
from django.utils import timezone

from .models import HelpStatus, MigrationFile, MigrationRequest

log = logging.getLogger(__name__)

#: How long one page may hold the request before another run may take over.
HOLD = timedelta(minutes=5)
#: Pages are resized to this many pixels on the long side before sending. Claude
#: reads at about this size anyway, and a phone's 12-megapixel photo is too big
#: to send as it is.
MAX_SIDE = 2000
REQUEST_TIMEOUT = 180

_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="notebook")

FIELDS = (
    "admission_number", "first_name", "last_name", "other_names", "sex", "class_name",
    "parent_name", "parent_phone", "parent_phone_alt", "amount_owed",
)

SCHEMA = {
    "type": "object",
    "properties": {
        "children": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    **{field: {"type": "string"} for field in FIELDS},
                    "hard_to_read": {"type": "boolean"},
                },
                "required": [*FIELDS, "hard_to_read"],
                "additionalProperties": False,
            },
        },
        "page_note": {"type": "string"},
    },
    "required": ["children", "page_note"],
    "additionalProperties": False,
}

SYSTEM = """You copy pupils' details from photos of a Nigerian school's own records:
class registers, admission books and fee notebooks, usually handwritten.

For every pupil on the page, return one entry:
- first_name, last_name (surname), other_names: as written. Registers often put the
  surname first; use the column headings or the school's usual layout to tell.
- admission_number: only if the page shows one. Otherwise "".
- sex: "Male" or "Female" only if the page says so (M/F, Boy/Girl). Otherwise "".
- class_name: the pupil's class. If it is clearly one of the school's classes listed
  below, use that exact spelling. Otherwise copy what the page says.
- parent_name, parent_phone, parent_phone_alt: as written. Phone numbers digits only.
- amount_owed: what the pupil still owes this term, in naira, digits only, if the
  page shows it. Otherwise "".
- hard_to_read: true if you were unsure of any part of this pupil's entry.

Rules:
- Copy, never guess. Leave a field "" rather than invent it.
- Skip crossed-out pupils and totals rows.
- If the page has no pupils on it, return no children and say what the page is in
  page_note. Otherwise page_note may be "".
"""


def configured() -> bool:
    return bool(settings.ANTHROPIC_API_KEY)


def _run(function, *args):
    """Hand work to the background pool. Tests replace this to run it in place."""
    _POOL.submit(_in_worker, function, *args)


def _in_worker(function, *args):
    try:
        return function(*args)
    except Exception:  # a background thread has nobody else to tell
        log.exception("Reading notebook pages failed")
    finally:
        close_old_connections()


def start(request: MigrationRequest) -> None:
    """Begin (or carry on) reading a request's pages, in the background."""
    if request.status == HelpStatus.READING and not _held(request):
        _run(read_request, request.pk)


def _held(request) -> bool:
    return bool(request.busy_until and request.busy_until > timezone.now())


def _claim(pk) -> bool:
    now = timezone.now()
    with transaction.atomic():
        request = MigrationRequest.all_objects.select_for_update().filter(pk=pk).first()
        if request is None or request.status != HelpStatus.READING:
            return False
        if request.busy_until and request.busy_until > now:
            return False
        request.busy_until = now + HOLD
        request.save(update_fields=["busy_until", "updated_at"])
    return True


def read_request(pk: int) -> None:
    """Read every unread page, then stage the batch or hand it to the team."""
    if not _claim(pk):
        return
    request = MigrationRequest.all_objects.select_related("school", "branch").get(pk=pk)
    try:
        if not configured():
            hand_to_team(request, "Automatic reading is not switched on.")
            return
        classes = _class_names(request)
        for page in request.files.filter(read_at__isnull=True):
            if page.is_readable:
                _read_one(page, classes)
            else:
                page.read_error = "Not a photo or PDF, so it was left for the team."
                page.read_at = timezone.now()
                page.save(update_fields=["read_error", "read_at"])
            MigrationRequest.all_objects.filter(pk=pk).update(
                busy_until=timezone.now() + HOLD
            )
        try:
            finish(request)
        except Exception:
            # Without this the page waits for ever, and every poll tries again.
            log.exception("Preparing the list for request %s failed", pk)
            request.refresh_from_db()
            if request.status == HelpStatus.READING:
                hand_to_team(request, "We couldn't prepare your list. The team has been told.")
    finally:
        MigrationRequest.all_objects.filter(pk=pk).update(busy_until=None)


def _read_one(page: MigrationFile, classes: list[str]) -> None:
    try:
        media_type, data = _prepared(page)
        page.rows = _ask(media_type, data, classes)
        page.read_error = ""
    except ReadError as problem:
        page.rows = []
        page.read_error = str(problem)[:300]
    page.read_at = timezone.now()
    page.save(update_fields=["rows", "read_error", "read_at"])


class ReadError(Exception):
    """A page that could not be read, in a sentence for the team."""


def _prepared(page: MigrationFile) -> tuple[str, bytes]:
    with page.file.open("rb") as handle:
        content = handle.read()
    if page.content_type == "application/pdf":
        return "application/pdf", content
    from PIL import Image, ImageOps, UnidentifiedImageError

    _open_heic()
    try:
        image = Image.open(BytesIO(content))
        image = ImageOps.exif_transpose(image).convert("RGB")
    except (UnidentifiedImageError, OSError) as exc:
        raise ReadError("This photo could not be opened.") from exc
    image.thumbnail((MAX_SIDE, MAX_SIDE))
    out = BytesIO()
    image.save(out, format="JPEG", quality=85)
    return "image/jpeg", out.getvalue()


def _open_heic() -> None:
    """Teach Pillow iPhone photos (HEIC/HEIF). Safari can send them as they are."""
    try:
        from pillow_heif import register_heif_opener
    except ImportError:  # pragma: no cover - installed with requirements.txt
        return
    register_heif_opener()


def _ask(media_type: str, data: bytes, classes: list[str]) -> list[dict]:
    import anthropic

    client = anthropic.Anthropic(
        api_key=settings.ANTHROPIC_API_KEY, timeout=REQUEST_TIMEOUT, max_retries=2
    )
    block_type = "document" if media_type == "application/pdf" else "image"
    listed = "\n".join(f"- {name}" for name in classes) or "(none set up yet)"
    try:
        response = client.messages.create(
            model=settings.NOTEBOOK_READER_MODEL,
            max_tokens=16000,
            system=SYSTEM,
            output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{
                "role": "user",
                "content": [
                    {
                        "type": block_type,
                        "source": {
                            "type": "base64",
                            "media_type": media_type,
                            "data": base64.standard_b64encode(data).decode("ascii"),
                        },
                    },
                    {"type": "text", "text": f"The school's classes:\n{listed}"},
                ],
            }],
        )
    except anthropic.AuthenticationError as exc:
        raise ReadError("The reading service turned the key down. Check ANTHROPIC_API_KEY.") from exc
    except anthropic.RateLimitError as exc:
        raise ReadError("The reading service was busy. The team can type this page in.") from exc
    except anthropic.APIStatusError as exc:
        raise ReadError(f"The reading service answered with an error ({exc.status_code}).") from exc
    except anthropic.APIConnectionError as exc:
        raise ReadError("The reading service could not be reached.") from exc

    if response.stop_reason == "refusal":
        raise ReadError("The reading service would not read this page.")
    if response.stop_reason == "max_tokens":
        raise ReadError("The page had more on it than could be read in one go.")
    text = next((block.text for block in response.content if block.type == "text"), "")
    try:
        answer = json.loads(text)
    except ValueError as exc:
        raise ReadError("The reading service's answer could not be understood.") from exc
    children = answer.get("children") or []
    return [
        {**{field: str(child.get(field) or "").strip() for field in FIELDS},
         "hard_to_read": bool(child.get("hard_to_read"))}
        for child in children
        if (child.get("first_name") or child.get("last_name"))
    ]


def _class_names(request) -> list[str]:
    from apps.academics.models import Class

    classes = Class.all_objects.filter(branch__school_id=request.school_id)
    if request.branch_id:
        classes = classes.filter(branch_id=request.branch_id)
    return sorted({c.display_name for c in classes})


# ---------------------------------------------------------------------------
# After reading
# ---------------------------------------------------------------------------


def finish(request: MigrationRequest) -> None:
    """Stage what was read for the school to check, or pass it all to the team."""
    pages = list(request.files.all())
    children = [child for page in pages for child in page.rows]
    if not children:
        hand_to_team(request, "No pupils could be read from the pages.")
        return
    batch = _stage(request, pages, children)
    unread = sum(1 for page in pages if page.read_error)
    request.batch = batch
    request.status = HelpStatus.READY
    request.reader_note = (
        f"{unread} page{'' if unread == 1 else 's'} could not be read." if unread else ""
    )
    request.save(update_fields=["batch", "status", "reader_note", "updated_at"])
    tell_school(request)
    if unread:
        tell_team(request, f"{unread} page(s) could not be read by the AI.")


def _stage(request: MigrationRequest, pages: list, children: list[dict]):
    """The children as a draft batch waiting for the school to check."""
    from . import staging

    content = build_workbook(request, children)
    parsed = staging.parse(content)
    return staging.stage(
        request.school, request.created_by,
        f"Notebook pages ({len(pages)} sent).xlsx", content, parsed,
    )


def restage(request: MigrationRequest) -> None:
    """Rebuild the draft batch from the pages' rows, after the school corrected some.

    Only a draft is replaced: once an import has started, what it wrote stands and
    is taken back with Undo, never rewritten here.
    """
    from .models import BatchStatus

    old = request.batch
    if old is not None and old.status != BatchStatus.DRAFT:
        raise ValueError("An import that has started can only be undone.")
    pages = list(request.files.all())
    children = [child for page in pages for child in page.rows]
    batch = _stage(request, pages, children)
    request.batch = batch
    request.save(update_fields=["batch", "updated_at"])
    if old is not None:
        if old.file:
            old.file.delete(save=False)
        old.delete()


def build_workbook(request: MigrationRequest, children: list[dict]) -> bytes:
    """The pupils as an onboarding workbook: a Students sheet, and opening balances."""
    from openpyxl import Workbook

    from apps.fees.models import Term

    from .sheets import FEES, STUDENTS

    terms = Term.all_objects.filter(branch__school_id=request.school_id, is_current=True)
    if request.branch_id:
        terms = terms.filter(branch_id=request.branch_id)
    term = terms.order_by("branch_id").first()
    campus = request.branch.name if request.branch_id else ""
    workbook = Workbook()
    students = workbook.active
    students.title = STUDENTS.name
    headings = {column.key: column.label for column in STUDENTS.columns}
    order = ("campus", "admission_number", "first_name", "last_name", "other_names", "sex",
             "school_class", "parent_name", "parent_phone", "parent_phone_alt")
    students.append([headings[key] for key in order])
    fees = workbook.create_sheet(FEES.name) if term else None
    if fees is not None:
        fee_headings = {column.key: column.label for column in FEES.columns}
        fees.append([fee_headings[key] for key in ("admission_number", "campus", "term", "kind",
                                                   "amount", "description")])
    for number, child in enumerate(children, start=1):
        admission = child["admission_number"] or f"NB{request.pk}-{number:03d}"
        values = {**child, "admission_number": admission, "school_class": child["class_name"],
                  "campus": campus}
        students.append([values.get(key, "") for key in order])
        owed = "".join(ch for ch in child.get("amount_owed", "") if ch.isdigit() or ch == ".")
        if fees is not None and owed and float(owed or 0) > 0:
            fees.append([admission, campus, term.name, "Opening balance", owed,
                         "Owed when the records came to SchoolCord"])
    out = BytesIO()
    workbook.save(out)
    return out.getvalue()


def hand_to_team(request: MigrationRequest, why: str) -> None:
    request.status = HelpStatus.WITH_TEAM
    request.reader_note = why[:300]
    request.save(update_fields=["status", "reader_note", "updated_at"])
    tell_team(request, why)


def tell_team(request: MigrationRequest, why: str = "", email: bool = True) -> None:
    from apps.accounts.models import User
    from apps.core.roles import Role
    from apps.notifications.delivery import notify
    from apps.notifications.models import Kind

    team = User.objects.filter(role=Role.PLATFORM_OWNER, is_active=True)
    title = f"{request.school.name}: {request.get_kind_display()}"
    body = why or "A school sent its records for the team to type in."
    path = reverse("records_help:detail", args=[request.pk])
    notify(team, kind=Kind.IMPORT, title=title, body=body, url=path)
    if email:
        email_team(title, body, path)


def tell_team_of_upload(request: MigrationRequest, files: int) -> None:
    """The moment a school sends photos or files, email the platform owner.

    Whether the AI reads them or the team types them in, the owner hears about it
    at once, with a link to the request.
    """
    from django.urls import reverse

    count = f"{files} file{'' if files == 1 else 's'}"
    reading = " The AI is reading them." if request.status == HelpStatus.READING else ""
    phone = f" Call or WhatsApp: {request.contact_phone}." if request.contact_phone else ""
    email_team(
        f"{request.school.name}: new {request.get_kind_display()}",
        f"{request.school.name} sent {count} ({request.get_kind_display()}).{reading}{phone}",
        reverse("records_help:detail", args=[request.pk]),
    )


def email_team(title: str, body: str, path: str) -> None:
    """Tell the platform owner by email as well, so a request is never waiting unseen."""
    from apps.core.emails import _site
    from apps.founding.notify import email_owner

    site = _site()
    link = f"\n\nOpen it: {site[0]}{path}" if site else ""
    email_owner(f"SchoolCord: {title}", f"{body}{link}\n")


def tell_school(request: MigrationRequest) -> None:
    from apps.notifications.delivery import notify, owners
    from apps.notifications.models import Kind

    people = owners(request.school_id)
    if request.created_by is not None:
        people = [request.created_by, *people]
    notify(
        people, kind=Kind.IMPORT, school_id=request.school_id,
        title="Your records are ready to check",
        body="Check every row, then import. Nothing is added until you do.",
        url=reverse("onboarding:help_detail", args=[request.pk]),
    )
