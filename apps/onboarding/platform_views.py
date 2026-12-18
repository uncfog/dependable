"""The SchoolCord team's side of Snap your notebook and Do it for us.

The team sees every school's requests, downloads what was sent, types it into
the onboarding workbook, and uploads the finished workbook here. It becomes a
draft batch in the school's own import list, and the school checks and imports
it. The team never imports into a school directly.
"""

from __future__ import annotations

from django.contrib import messages
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.generic import View

from apps.core.spreadsheets import WorkbookError
from apps.core.views import RoleDashboardMixin

from . import reader, staging
from .help_views import _file_response, hard_to_read
from .models import HelpStatus, MigrationFile, MigrationRequest
from .views import UploadForm


class _TeamView(RoleDashboardMixin, View):
    home_url_name = "core:platform_overview"


class RequestListView(_TeamView):
    def get(self, request):
        everything = MigrationRequest.all_objects.select_related("school", "batch")
        return render(request, "onboarding/platform_list.html", {
            "open": list(everything.exclude(status=HelpStatus.CLOSED)[:200]),
            "closed": list(everything.filter(status=HelpStatus.CLOSED)[:50]),
            "page_title": "Records to type in",
        })


class RequestDetailView(_TeamView):
    def get(self, request, pk):
        return self._page(request, pk, UploadForm())

    def post(self, request, pk):
        help_request = get_object_or_404(MigrationRequest.all_objects, pk=pk)
        if request.POST.get("action") == "close":
            help_request.status = HelpStatus.CLOSED
            help_request.closed_at = timezone.now()
            help_request.save(update_fields=["status", "closed_at", "updated_at"])
            messages.info(request, "Closed.")
            return HttpResponseRedirect(reverse("records_help:list"))

        form = UploadForm(request.POST, request.FILES)
        if form.is_valid():
            name = form.cleaned_data["upload"].name
            try:
                content = staging.as_workbook(name, form.cleaned_data["upload"].read())
                parsed = staging.parse(content)
            except WorkbookError as problem:
                form.add_error("upload", str(problem))
            else:
                if not any(sheet.rows for sheet in parsed.values()):
                    form.add_error("upload", "There is nothing to import in that file.")
                else:
                    batch = staging.stage(help_request.school, request.user, name, content, parsed)
                    help_request.batch = batch
                    help_request.status = HelpStatus.READY
                    help_request.save(update_fields=["batch", "status", "updated_at"])
                    reader.tell_school(help_request)
                    messages.success(
                        request, f"Sent to {help_request.school.name} to check and import."
                    )
                    return HttpResponseRedirect(reverse("records_help:detail", args=[pk]))
        return self._page(request, pk, form)

    def _page(self, request, pk, form):
        help_request = get_object_or_404(
            MigrationRequest.all_objects.select_related("school", "created_by", "batch"), pk=pk
        )
        return render(request, "onboarding/platform_detail.html", {
            "help": help_request,
            "pages": list(help_request.files.all()),
            "unsure": hard_to_read(help_request),
            "form": form,
            "page_title": help_request.school.name,
        })


class RequestFileView(_TeamView):
    def get(self, request, pk):
        return _file_response(get_object_or_404(MigrationFile, pk=pk))
