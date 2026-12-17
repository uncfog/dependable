"""Join the Pioneers: the application form (/founding/) and the quote it gives."""

from __future__ import annotations

import hmac
import json
import re

from django.conf import settings
from django.http import HttpResponseForbidden, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from apps.core.ratelimit import HOUR, Limit, client_ip

from .forms import FoundingApplicationForm
from .matching import resolve_near_match
from .models import EventKind, FoundingApplication, FoundingEvent
from .notify import notify_new_application, telegram_call
from .places import button
from .services import apply_quote, page_context

#: Applications from one address in an hour. A school office can share an address,
#: but no one needs to apply more than a few times.
APPLY_CLIENT = Limit("founding-apply-client", 10, HOUR)


class ApplyView(View):
    template_name = "founding/apply.html"

    def _render(self, request, form, status=200):
        return render(request, self.template_name, {
            **page_context(),
            "form": form,
            "button": button(),
            "public_preview": True,
            "page_title": "Join the Pioneers",
        }, status=status)

    def get(self, request):
        FoundingEvent.objects.create(kind=EventKind.FORM_VIEW)
        return self._render(request, FoundingApplicationForm())

    def post(self, request):
        form = FoundingApplicationForm(request.POST)
        if form.is_bot():
            return HttpResponseRedirect(reverse("founding:apply"))
        if not APPLY_CLIENT.allow(client_ip(request)):
            form.is_valid()
            form.add_error(None, "Too many tries from here. Please message us on WhatsApp instead.")
            return self._render(request, form, status=429)
        if not form.is_valid():
            return self._render(request, form, status=400)
        application = apply_quote(form.save(commit=False))
        # Full up: the same form puts the school on the waitlist for the next group.
        application.waitlist = button()["waitlist"]
        application.save()
        FoundingEvent.objects.create(kind=EventKind.SUBMIT)
        notify_new_application(application)
        return HttpResponseRedirect(reverse("founding:thanks", args=[application.public_id]))


class PricingView(View):
    """The public pricing page: the tiers, the setup fee and the founding perks."""

    def get(self, request):
        FoundingEvent.objects.create(kind=EventKind.PRICING_VIEW)
        return render(request, "founding/pricing.html", {
            **page_context(),
            "public_preview": True,
            "page_title": "Pricing",
        })


class ThanksView(View):
    template_name = "founding/thanks.html"

    def get(self, request, public_id):
        application = get_object_or_404(FoundingApplication, public_id=public_id)
        return render(request, self.template_name, {
            **page_context(),
            "application": application,
            "public_preview": True,
            "page_title": "Your SchoolCord quote",
        })


@method_decorator(csrf_exempt, name="dispatch")
class TelegramWebhookView(View):
    """Your Confirm / Reject taps on a near-match message.

    Accepted only with Telegram's secret-token header, and only from your chat.
    Always answers 200 so Telegram doesn't retry; what happened goes back to you
    in the chat.
    """

    http_method_names = ["post"]

    def post(self, request):
        secret = settings.TELEGRAM_WEBHOOK_SECRET
        given = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not secret or not hmac.compare_digest(given, secret):
            return HttpResponseForbidden()
        try:
            update = json.loads(request.body or b"{}")
        except ValueError:
            return JsonResponse({"ok": True})
        query = update.get("callback_query") or {}
        chat_id = str(((query.get("message") or {}).get("chat") or {}).get("id", ""))
        if not query or chat_id != str(settings.TELEGRAM_CHAT_ID):
            return JsonResponse({"ok": True})
        match = re.fullmatch(r"f([cr]):(\d+):(\d+)", query.get("data") or "")
        if match:
            answer = resolve_near_match(int(match.group(2)), int(match.group(3)), confirm=match.group(1) == "c")
        else:
            answer = "I didn't understand that button."
        telegram_call("answerCallbackQuery", {"callback_query_id": query.get("id"), "text": answer[:190]})
        message = query.get("message") or {}
        if message.get("message_id"):
            telegram_call("editMessageText", {
                "chat_id": chat_id, "message_id": message["message_id"],
                "text": f"{message.get('text', '')}\n\n{answer}"[:4000],
            })
        return JsonResponse({"ok": True})
