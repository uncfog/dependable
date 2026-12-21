"""The school's side of Snap your notebook and Do it for us.

Both send files to be typed in, by the AI or by the SchoolCord team, and both
end the same way: a draft batch the school checks and imports itself.
"""

from __future__ import annotations

import os

from django import forms
from django.contrib import messages
from django.http import FileResponse, Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.generic import View

from apps.core.forms import StyledFormMixin
from apps.students.validators import normalise_phone

from . import reader
from .models import BatchStatus, HelpKind, HelpStatus, MigrationFile, MigrationRequest
from .views import ImportMixin

MAX_FILES = 40
MAX_FILE_BYTES = 15 * 1024 * 1024

PHOTO_TYPES = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".webp": "image/webp", ".heic": "image/heic", ".heif": "image/heif",
    ".pdf": "application/pdf",
}
#: Do it for us takes whatever the school keeps its records in.
ANY_TYPES = {
    **PHOTO_TYPES,
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
    ".csv": "text/csv",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
}


class HelpForm(StyledFormMixin, forms.Form):
    contact_phone = forms.CharField(
        label="A phone number we can call or WhatsApp", max_length=20,
        help_text="Only used about moving your records.",
    )
    note = forms.CharField(
        label="Anything we should know", required=False, max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="For example: which notebook is this term's, or how your classes are named.",
    )

    def __init__(self, *args, phone_required=True, school=None, with_class=False, **kwargs):
        super().__init__(*args, **kwargs)
        from apps.academics.models import Class
        from apps.schools.models import Branch

        if with_class and school is not None:
            classes = Class.all_objects.filter(
                branch__school=school, is_active=True
            ).select_related("branch").order_by("branch_id", "level", "year_in_level", "stream", "name")
            if classes.exists():
                self.fields["school_class"] = forms.ModelChoiceField(
                    label="Which class is this register for?", queryset=classes, required=False,
                    empty_label="More than one class, or not sure",
                    help_text="Pupils with no class on the page go into this class and are "
                              "charged its fees for this term.",
                )

        branches = Branch.all_objects.filter(school=school) if school else Branch.all_objects.none()
        if branches.count() > 1:
            self.fields["branch"] = forms.ModelChoiceField(
                label="Which campus are these records for?", queryset=branches,
                empty_label="Choose a campus",
                help_text="Send each campus's pages separately.",
            )
            self.order_fields(["branch"])
        self.fields["contact_phone"].required = phone_required
        if not phone_required:
            self.fields["contact_phone"].label = "A phone number, in case we have a question"

    def clean(self):
        cleaned = super().clean()
        branch, klass = cleaned.get("branch"), cleaned.get("school_class")
        if branch is not None and klass is not None and klass.branch_id != branch.pk:
            self.add_error("school_class", f"{klass.display_name} is not at {branch.name}.")
        return cleaned

    def clean_contact_phone(self):
        value = (self.cleaned_data.get("contact_phone") or "").strip()
        if not value:
            return ""
        phone = normalise_phone(value)
        if len(phone) != 11 or not phone.startswith("0"):
            raise forms.ValidationError("Write it like 08031234567.")
        return phone


def _branch_of(school_class):
    return school_class.branch if school_class is not None else None


def _check_files(uploads, allowed: dict) -> tuple[list[tuple], str]:
    """The uploads with their types, or an error to show."""
    if len(uploads) > MAX_FILES:
        return [], f"Send up to {MAX_FILES} files at a time. Send the rest in a second request."
    checked = []
    for upload in uploads:
        ext = os.path.splitext(upload.name or "")[1].lower()
        if ext not in allowed:
            names = ", ".join(sorted({e.lstrip(".") for e in allowed}))
            return [], f"{upload.name} can't be sent. These kinds can: {names}."
        if upload.size > MAX_FILE_BYTES:
            return [], (
                f"{upload.name} is {upload.size / 1_048_576:.1f} MB. Each file can be up to "
                f"{MAX_FILE_BYTES // 1_048_576} MB."
            )
        checked.append((upload, allowed[ext]))
    return checked, ""


class _SendView(ImportMixin, View):
    kind: str = ""
    template_name = ""
    allowed: dict = {}
    files_required = True

    def get(self, request):
        return self._page(request, self._form())

    def _form(self, data=None):
        return HelpForm(
            data, phone_required=self.kind == HelpKind.ASSISTED,
            school=self.request.user.school, with_class=self.kind == HelpKind.SNAP,
        )

    def post(self, request):
        school = request.user.school
        if school is None:
            raise Http404("Records are sent from inside a school.")
        form = self._form(request.POST)
        uploads = request.FILES.getlist("pages")
        files, problem = _check_files(uploads, self.allowed)
        if not problem and self.files_required and not files:
            problem = "Add at least one photo."
        if not form.is_valid() or problem:
            return self._page(request, form, problem)

        status = self._first_status()
        help_request = MigrationRequest.objects.create(
            school=school, kind=self.kind, status=status, created_by=request.user,
            branch=form.cleaned_data.get("branch") or _branch_of(form.cleaned_data.get("school_class")),
            school_class=form.cleaned_data.get("school_class"),
            contact_phone=form.cleaned_data["contact_phone"],
            note=form.cleaned_data["note"],
        )
        for upload, content_type in files:
            page = MigrationFile(
                request=help_request, name=(upload.name or "file")[:200],
                size=upload.size or 0, content_type=content_type,
            )
            page.file.save(upload.name or "file", upload, save=False)
            page.save()

        reader.tell_team_of_upload(help_request, len(files))
        if status == HelpStatus.READING:
            reader.start(help_request)
        else:
            reader.tell_team(help_request, self._team_note(help_request), email=False)
        return HttpResponseRedirect(help_request.get_absolute_url())

    def _first_status(self):
        return HelpStatus.WITH_TEAM

    def _team_note(self, help_request) -> str:
        return ""

    def _page(self, request, form, problem=""):
        return render(request, self.template_name, {
            "form": form,
            "problem": problem,
            "max_files": MAX_FILES,
            "accept": ",".join(sorted(self.allowed)),
            "reader_on": reader.configured(),
            "page_title": HelpKind(self.kind).label,
        })


class SnapView(_SendView):
    kind = HelpKind.SNAP
    template_name = "onboarding/snap.html"
    allowed = PHOTO_TYPES

    def _first_status(self):
        return HelpStatus.READING if reader.configured() else HelpStatus.WITH_TEAM

    def _team_note(self, help_request) -> str:
        return "Photos of a school's notebook, to type in."


class AssistView(_SendView):
    kind = HelpKind.ASSISTED
    template_name = "onboarding/assist.html"
    allowed = ANY_TYPES
    files_required = False

    def _team_note(self, help_request) -> str:
        count = help_request.files.count()
        return f"Asked for help moving their records. {count} file(s) sent."


#: What a school may correct on a pupil the AI read.
EDITABLE = ("first_name", "last_name", "class_name", "parent_phone", "amount_owed")

#: The steps a school watches while its pages are read, in order.
STEPS = (
    ("received", "Photos received"),
    ("reading", "Reading your pages"),
    ("checking", "Checking names and classes"),
    ("ready", "Ready for you"),
)


def progress(help_request) -> dict:
    """Where the reading has got to, for the live steps on the request's page."""
    pages = list(help_request.files.all())
    done = sum(1 for page in pages if page.read_at)
    status = help_request.status
    if status == HelpStatus.READING:
        stage = "checking" if pages and done == len(pages) else "reading"
    else:
        stage = {HelpStatus.READY: "ready", HelpStatus.WITH_TEAM: "team"}.get(status, "closed")
    order = [key for key, _ in STEPS]
    here = order.index(stage) if stage in order else len(order)
    steps = []
    for number, (key, label) in enumerate(STEPS):
        state = "done" if number < here or stage == "ready" else "now" if number == here else "waiting"
        if key == "reading":
            label = f"Reading page {min(done + 1, len(pages))} of {len(pages)}" if state == "now" else (
                f"Read {len(pages)} page{'' if len(pages) == 1 else 's'}" if state == "done" else label
            )
        steps.append({"key": key, "label": label, "state": state})
    lines = []
    next_up = True
    for page in pages:
        if page.read_at:
            state = "left" if page.read_error else "done"
        elif next_up and stage == "reading":
            state, next_up = "now", False
        else:
            state = "waiting"
        lines.append({"name": page.name, "state": state, "pupils": len(page.rows)})
    return {"status": status, "stage": stage, "read": done, "total": len(pages),
            "steps": steps, "pages": lines}


def pupils(help_request, show_all=False, data=None, errors=None) -> list[dict]:
    """Each pupil the AI read, to check. By default only those it was unsure of.

    A posted form overlays what was typed, so a mistake is shown where it was made.
    """
    items = []
    for page in help_request.files.all():
        for index, child in enumerate(page.rows):
            key = f"f{page.pk}-{index}"
            if data is not None:
                if f"{key}-first_name" not in data:
                    continue
            elif not (show_all or child.get("hard_to_read")):
                continue
            values = {f: (data.get(f"{key}-{f}", "") if data is not None else child.get(f, ""))
                      for f in EDITABLE}
            items.append({
                "key": key, "page": page, "index": index, "flagged": child.get("hard_to_read"),
                "values": values, "error": (errors or {}).get(key, ""),
            })
    return items


def _clean(values: dict) -> tuple[dict, str]:
    """One pupil's corrected fields, or what is wrong with them."""
    out = {name: " ".join((values.get(name) or "").split()) for name in EDITABLE}
    if not (out["first_name"] or out["last_name"]):
        return out, "Write the pupil's name."
    if out["parent_phone"]:
        phone = normalise_phone(out["parent_phone"])
        if len(phone) != 11 or not phone.startswith("0"):
            return out, "Write the phone like 08031234567, or leave it empty."
        out["parent_phone"] = phone
    owed = out["amount_owed"].replace(",", "").replace("\u20a6", "").replace(" ", "")
    if owed and not owed.replace(".", "", 1).isdigit():
        return out, "Write what is owed in digits, for example 25000, or leave it empty."
    out["amount_owed"] = owed
    return out, ""


def hard_to_read(help_request) -> list[str]:
    """The pupils the AI was unsure of, for the school to look at closely."""
    names = []
    for page in help_request.files.all():
        for child in page.rows:
            if child.get("hard_to_read"):
                names.append(
                    " ".join(p for p in (child.get("first_name"), child.get("last_name")) if p)
                )
    return names


def _can_edit(help_request) -> bool:
    batch = help_request.batch
    return help_request.status == HelpStatus.READY and batch is not None \
        and batch.status == BatchStatus.DRAFT


class HelpDetailView(ImportMixin, View):
    def get(self, request, pk):
        help_request = get_object_or_404(MigrationRequest.objects, pk=pk)
        reader.start(help_request)  # carries on if the server stopped mid-way
        return self._page(request, help_request, show_all=bool(request.GET.get("all")))

    def _page(self, request, help_request, show_all=False, data=None, errors=None):
        pages = list(help_request.files.all())
        can_edit = _can_edit(help_request)
        items = pupils(help_request, show_all, data, errors) if can_edit else []
        return render(request, "onboarding/help_detail.html", {
            "help": help_request,
            "pages": pages,
            "read_count": sum(1 for page in pages if page.read_at),
            "unsure": hard_to_read(help_request),
            "progress": progress(help_request),
            "can_edit": can_edit,
            "pupils": items,
            "show_all": show_all,
            "class_names": reader._class_names(help_request) if items else [],
            "flagged_total": len(hard_to_read(help_request)),
            "page_title": help_request.get_kind_display(),
        })


class HelpProgressView(ImportMixin, View):
    """The steps as JSON, for the page to update without reloading."""

    def get(self, request, pk):
        help_request = get_object_or_404(MigrationRequest.objects, pk=pk)
        reader.start(help_request)
        response = JsonResponse(progress(help_request))
        response["Cache-Control"] = "no-store"
        return response


class HelpReviewView(ImportMixin, View):
    """The school's corrections to what the AI read: saved, then checked again."""

    http_method_names = ["post"]

    def post(self, request, pk):
        help_request = get_object_or_404(MigrationRequest.objects, pk=pk)
        if not _can_edit(help_request):
            messages.error(request, "These can't be changed now.")
            return HttpResponseRedirect(help_request.get_absolute_url())
        data = request.POST
        errors, cleaned = {}, {}
        for item in pupils(help_request, data=data):
            values, problem = _clean({f: data.get(f"{item['key']}-{f}", "") for f in EDITABLE})
            if problem:
                errors[item["key"]] = problem
            cleaned[item["key"]] = values
        if errors:
            return HelpDetailView()._page(
                request, help_request, show_all=bool(data.get("all")), data=data, errors=errors
            )
        for page in help_request.files.all():
            changed = False
            for index, child in enumerate(page.rows):
                values = cleaned.get(f"f{page.pk}-{index}")
                if values is not None:
                    child.update(values)
                    child["hard_to_read"] = False
                    changed = True
            if changed:
                page.save(update_fields=["rows"])
        try:
            reader.restage(help_request)
        except Exception:
            reader.log.exception("Saving corrections for request %s failed", help_request.pk)
            messages.error(request, "Your changes are saved, but the list could not be rebuilt. Try again.")
            return HttpResponseRedirect(help_request.get_absolute_url())
        messages.success(
            request, f"Saved. {len(cleaned)} pupil{'' if len(cleaned) == 1 else 's'} checked."
        )
        return HttpResponseRedirect(help_request.get_absolute_url())


class HelpRetryView(ImportMixin, View):
    """Make a new list of the pupils an earlier import of these pages left out."""

    http_method_names = ["post"]

    def post(self, request, pk):
        help_request = get_object_or_404(MigrationRequest.objects, pk=pk)
        try:
            batch = reader.retry_left_out(help_request)
        except ValueError as exc:
            messages.info(request, str(exc))
            return HttpResponseRedirect(help_request.get_absolute_url())
        left = batch.rows.filter(sheet="students").count()
        messages.success(
            request, f"{left} pupil{'' if left == 1 else 's'} ready to check again. "
                     f"Each has a new admission number."
        )
        return HttpResponseRedirect(batch.get_absolute_url())


class HelpFileView(ImportMixin, View):
    """One file the school sent, back to the school."""

    def get(self, request, pk):
        page = get_object_or_404(
            MigrationFile.objects.filter(request__in=MigrationRequest.objects.all()), pk=pk
        )
        return _file_response(page, inline=bool(request.GET.get("inline")) and page.is_readable)


def _file_response(page: MigrationFile, inline: bool = False):
    if not page.file:
        raise Http404("This file has been removed.")
    return FileResponse(page.file.open("rb"), as_attachment=not inline, filename=page.name,
                        content_type=page.content_type or "application/octet-stream")


class HelpCancelView(ImportMixin, View):
    http_method_names = ["post"]

    def post(self, request, pk):
        help_request = get_object_or_404(MigrationRequest.objects, pk=pk)
        if help_request.status != HelpStatus.CLOSED:
            help_request.status = HelpStatus.CLOSED
            help_request.closed_at = timezone.now()
            help_request.save(update_fields=["status", "closed_at", "updated_at"])
            messages.info(request, "Request closed.")
        return HttpResponseRedirect(help_request.get_absolute_url())
