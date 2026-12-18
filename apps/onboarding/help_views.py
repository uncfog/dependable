"""The school's side of Snap your notebook and Do it for us.

Both send files to be typed in, by the AI or by the SchoolCord team, and both
end the same way: a draft batch the school checks and imports itself.
"""

from __future__ import annotations

import os

from django import forms
from django.contrib import messages
from django.http import FileResponse, Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.generic import View

from apps.core.forms import StyledFormMixin
from apps.students.validators import normalise_phone

from . import reader
from .models import HelpKind, HelpStatus, MigrationFile, MigrationRequest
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

    def __init__(self, *args, phone_required=True, school=None, **kwargs):
        super().__init__(*args, **kwargs)
        from apps.schools.models import Branch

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

    def clean_contact_phone(self):
        value = (self.cleaned_data.get("contact_phone") or "").strip()
        if not value:
            return ""
        phone = normalise_phone(value)
        if len(phone) != 11 or not phone.startswith("0"):
            raise forms.ValidationError("Write it like 08031234567.")
        return phone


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
            school=self.request.user.school,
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
            branch=form.cleaned_data.get("branch"),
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

        if status == HelpStatus.READING:
            reader.start(help_request)
        else:
            reader.tell_team(help_request, self._team_note(help_request))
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


class HelpDetailView(ImportMixin, View):
    def get(self, request, pk):
        help_request = get_object_or_404(MigrationRequest.objects, pk=pk)
        reader.start(help_request)  # carries on if the server stopped mid-way
        pages = list(help_request.files.all())
        return render(request, "onboarding/help_detail.html", {
            "help": help_request,
            "pages": pages,
            "read_count": sum(1 for page in pages if page.read_at),
            "unsure": hard_to_read(help_request),
            "page_title": help_request.get_kind_display(),
        })


class HelpFileView(ImportMixin, View):
    """One file the school sent, back to the school."""

    def get(self, request, pk):
        page = get_object_or_404(
            MigrationFile.objects.filter(request__in=MigrationRequest.objects.all()), pk=pk
        )
        return _file_response(page)


def _file_response(page: MigrationFile):
    if not page.file:
        raise Http404("This file has been removed.")
    return FileResponse(page.file.open("rb"), as_attachment=True, filename=page.name,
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
