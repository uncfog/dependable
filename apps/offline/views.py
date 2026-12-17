"""The offline workspace and the two calls it makes: the snapshot down, the queue up."""

from __future__ import annotations

import json

from django.conf import settings
from django.contrib import messages
from django.http import Http404, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import redirect
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from apps.core.permissions import Capability, CapabilityRequiredMixin

from . import snapshot, sync
from .models import SyncConflict

#: Roles that work for a school and so may keep a copy of it on a device.
STAFF_ROLES = {"school_owner", "principal", "bursar"}


def offline_allowed(user) -> bool:
    return bool(
        settings.OFFLINE_ENABLED and user.is_authenticated and user.school_id
        and getattr(user, "role", "") in STAFF_ROLES and user.is_active
    )


def _json_error(code: str, message: str, status: int) -> JsonResponse:
    response = JsonResponse({"error": code, "message": message}, status=status)
    response["Cache-Control"] = "no-store"
    return response


class OfficeView(TemplateView):
    """The workspace's shell. It holds no data at all, so the service worker may keep
    it: everything on screen comes from this device's own store once unlocked.

    Opened while signed out (from the home screen, say) it still renders, and the
    script decides: a device that was set up unlocks with its PIN; one that wasn't
    is sent to sign in.
    """

    template_name = "offline/office.html"

    def get(self, request, *args, **kwargs):
        if not settings.OFFLINE_ENABLED:
            raise Http404
        response = super().get(request, *args, **kwargs)
        response["Cache-Control"] = "no-cache"
        return response


class SnapshotView(View):
    def get(self, request):
        if not request.user.is_authenticated:
            return _json_error("signed_out", "Sign in to update this device.", 401)
        if not offline_allowed(request.user):
            return _json_error("not_allowed", "Working offline is for school staff.", 403)
        data = snapshot.build(request.user)
        # The page and the service worker send this back with each batch of changes.
        data["csrf"] = get_token(request)
        response = JsonResponse(data)
        response["Cache-Control"] = "no-store"
        return response


class SyncView(View):
    """POST {"device": "...", "actions": [{id, kind, created_at, data}, ...]}.

    CSRF-protected like every form: the page and the service worker send the token.
    """

    def post(self, request):
        if not request.user.is_authenticated:
            return _json_error("signed_out", "Sign in again to send your changes.", 401)
        if not offline_allowed(request.user):
            return _json_error("not_allowed", "Working offline is for school staff.", 403)
        try:
            body = json.loads(request.body or b"{}")
        except ValueError:
            return _json_error("bad_request", "That didn't arrive in one piece. Try again.", 400)
        if not isinstance(body, dict):
            return _json_error("bad_request", "That didn't arrive in one piece. Try again.", 400)
        results = sync.process(request.user, str(body.get("device") or ""), body.get("actions"))
        response = JsonResponse({"results": results, "server_time": timezone.now().isoformat()})
        response["Cache-Control"] = "no-store"
        return response


class ConflictListView(CapabilityRequiredMixin, TemplateView):
    """Offline changes that met a newer change, or a closed term, for someone to check."""

    capability = Capability.MANAGE_STUDENTS
    template_name = "offline/conflicts.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rows = SyncConflict.objects.select_related("user", "reviewed_by")
        context.update(
            page_title="Offline changes to check",
            waiting=list(rows.filter(reviewed_at__isnull=True)[:200]),
            reviewed=list(rows.filter(reviewed_at__isnull=False).order_by("-reviewed_at")[:50]),
        )
        return context

    def post(self, request, *args, **kwargs):
        pk = request.POST.get("conflict", "")
        if pk.isdigit():
            updated = SyncConflict.objects.filter(pk=pk, reviewed_at__isnull=True).update(
                reviewed_at=timezone.now(), reviewed_by=request.user,
            )
            if updated:
                messages.success(request, "Marked as checked.")
        return redirect("offline:conflicts")
