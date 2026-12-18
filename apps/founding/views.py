"""Join the Pioneers: the application form (/founding/) and the quote it gives."""

from __future__ import annotations

import hmac
import json
import re

from django.conf import settings
from django.http import HttpResponseForbidden, HttpResponseRedirect, JsonResponse
from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from apps.core.ratelimit import HOUR, Limit, client_ip

from .forms import PioneerApplicationForm
from .matching import resolve_auto_match, resolve_near_match
from .models import EventKind, FoundingEvent, Status
from .notify import notify_new_application, telegram_call, telegram_chat_id
from .places import button
from .services import apply_quote, page_context, refresh_quote
from .tokens import quote_path, read_token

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
        return self._render(request, PioneerApplicationForm())

    def post(self, request):
        form = PioneerApplicationForm(request.POST)
        if form.is_bot():
            return HttpResponseRedirect(reverse("founding:apply"))
        if not APPLY_CLIENT.allow(client_ip(request)):
            form.is_valid()
            form.add_error(None, "Too many tries from here. Please message us on WhatsApp instead.")
            return self._render(request, form, status=429)
        if not form.is_valid():
            return self._render(request, form, status=400)
        # Full up: the same form saves the school on the waiting list instead.
        application = apply_quote(form.save(commit=False))
        application.save()
        FoundingEvent.objects.create(kind=EventKind.SUBMIT)
        notify_new_application(application)
        return HttpResponseRedirect(quote_path(application))


class PricingView(View):
    """The public pricing page: the tiers, the setup fee and the founding perks."""

    def get(self, request):
        FoundingEvent.objects.create(kind=EventKind.PRICING_VIEW)
        return render(request, "founding/pricing.html", {
            **page_context(),
            "public_preview": True,
            "page_title": "Pricing",
        })


class QuoteView(View):
    """One applicant's quote, reached only by its signed link.

    Never lists or searches applications, and a forged or unknown token is a
    plain 404, so the page can't be used to find out about anyone else.
    """

    template_name = "founding/quote.html"

    def _application(self, token):
        application = read_token(token)
        if application is None:
            raise Http404
        return application

    def get(self, request, token):
        application = self._application(token)
        expired = application.quote_has_expired()
        if expired and application.status == Status.QUOTED:
            application.status = Status.EXPIRED
            application.save(update_fields=["status"])
        response = render(request, self.template_name, {
            **page_context(price_lock=application.price_lock),
            "application": application,
            "expired": expired,
            "waiting": application.status == Status.WAITING,
            "public_preview": True,
            "page_title": "Your SchoolCord quote",
        })
        response["Referrer-Policy"] = "no-referrer"
        response["X-Robots-Tag"] = "noindex"
        return response

    def post(self, request, token):
        """Ask for a fresh quote after this one expired."""
        application = self._application(token)
        if request.POST.get("action") == "refresh" and refresh_quote(application):
            from .notify import send_telegram, application_summary

            send_telegram("Fresh quote requested\n" + application_summary(application))
        return HttpResponseRedirect(request.path)


@method_decorator(csrf_exempt, name="dispatch")
class TelegramWebhookView(View):
    """Your taps in Telegram: Confirm / Reject on a near match, and Looks right /
    Not theirs on an automatic one.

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
        if not query or chat_id != telegram_chat_id():
            return JsonResponse({"ok": True})
        data = query.get("data") or ""
        near = re.fullmatch(r"f([cr]):(\d+):(\d+)", data)
        auto = re.fullmatch(r"a([cu]):(\d+):(\d+)", data)
        if near:
            answer = resolve_near_match(int(near.group(2)), int(near.group(3)), confirm=near.group(1) == "c")
        elif auto:
            answer = resolve_auto_match(int(auto.group(2)), int(auto.group(3)), confirm=auto.group(1) == "c")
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
