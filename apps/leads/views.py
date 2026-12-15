"""The landing page's chat widget and quick poll, and the platform owner's list.

The two public doors take a POST and nothing else. With script, the page sends
them with fetch and reads JSON; without, the form posts and the visitor is sent
back to the landing page with a thank-you. Both are rate limited by address and
carry a honeypot field, since anyone on the internet can reach them.
"""

from __future__ import annotations

from collections import Counter

from django.contrib import messages
from django.db.models import Count
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from apps.core.ratelimit import LEAD_CLIENT, client_ip
from apps.core.views import RoleDashboardMixin

from .forms import ChatForm, PollForm
from .models import ChatEnquiry, PollResponse, Reason, Who


def _wants_json(request) -> bool:
    return "application/json" in request.headers.get("Accept", "")


class _PublicPost(View):
    form_class = None
    anchor = ""
    thanks = ""
    http_method_names = ["post"]

    def post(self, request):
        if not LEAD_CLIENT.allow(client_ip(request)):
            return self._reply(request, ok=False, status=429,
                               errors={"__all__": ["Too many messages from here. Please try again later, or reach us on WhatsApp."]})
        form = self.form_class(request.POST)
        if form.is_bot():
            return self._reply(request, ok=True)
        if not form.is_valid():
            errors = {field: [str(e) for e in errs] for field, errs in form.errors.items()}
            return self._reply(request, ok=False, status=400, errors=errors)
        form.save()
        return self._reply(request, ok=True)

    def _reply(self, request, ok, status=200, errors=None):
        if _wants_json(request):
            return JsonResponse({"ok": ok, "errors": errors or {}}, status=status)
        if ok:
            messages.success(request, self.thanks)
        else:
            messages.error(request, "Something was missing. Please answer each question and try again.")
        return HttpResponseRedirect(reverse("core:landing") + "#" + self.anchor)


class ChatView(_PublicPost):
    form_class = ChatForm
    anchor = "contact"
    thanks = "Thank you. We have your answers and will reach out soon."


class PollView(_PublicPost):
    form_class = PollForm
    anchor = "poll"
    thanks = "Thank you for answering the poll."


class PlatformEnquiriesView(RoleDashboardMixin, TemplateView):
    """What visitors told the chat widget, and how the poll is answering."""

    home_url_name = "core:platform_overview"
    template_name = "leads/platform_enquiries.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Enquiries"
        context["open"] = list(ChatEnquiry.objects.filter(handled_at__isnull=True)[:200])
        context["handled"] = list(ChatEnquiry.objects.filter(handled_at__isnull=False)[:50])

        counts = Counter(
            {(row["who"], row["reason"]): row["n"]
             for row in PollResponse.objects.values("who", "reason").annotate(n=Count("id"))}
        )
        context["poll_reasons"] = Reason.choices
        context["poll_rows"] = [
            {
                "label": label,
                "cells": [counts[(who, reason)] for reason, _ in Reason.choices],
                "total": sum(counts[(who, reason)] for reason, _ in Reason.choices),
            }
            for who, label in Who.choices
        ]
        context["poll_total"] = sum(counts.values())
        context["poll_comments"] = list(PollResponse.objects.exclude(comment="")[:50])
        return context


class HandleEnquiryView(RoleDashboardMixin, View):
    """Mark an enquiry followed up, or open it again."""

    home_url_name = "core:platform_overview"
    http_method_names = ["post"]

    def post(self, request, pk):
        enquiry = get_object_or_404(ChatEnquiry, pk=pk)
        enquiry.handled_at = None if enquiry.handled_at else timezone.now()
        enquiry.save(update_fields=["handled_at"])
        return HttpResponseRedirect(reverse("leads:platform"))
