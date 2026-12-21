"""Join the Founding School Cohort: the application form (/founding/) and the quote it gives."""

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

from . import config
from .forms import PioneerApplicationForm
from .matching import resolve_auto_match, resolve_go_live_auto, resolve_go_live_near, resolve_near_match
from .models import EventKind, FoundingEvent, PioneerSettings, Status
from .notify import notify_new_application, telegram_call, telegram_chat_id
from .places import button
from .services import apply_quote, page_context, refresh_quote
from .tokens import quote_path, read_token

#: Applications from one address in an hour. A school office can share an address,
#: but no one needs to apply more than a few times.
APPLY_CLIENT = Limit("founding-apply-client", 10, HOUR)


class ApplyView(View):
    """The Pioneers form.

    The Pioneers lead straight to sign-up: this address sends GET and POST
    alike there. The form is only the waiting list, once the group is full or
    closed. Schools already part-way through it (quoted, slot paid, approved)
    finish through their quote link and the admin.
    """

    template_name = "founding/apply.html"

    def dispatch(self, request, *args, **kwargs):
        if not button()["waitlist"]:
            return HttpResponseRedirect(reverse("core:signup"))
        return super().dispatch(request, *args, **kwargs)

    def _render(self, request, form, status=200):
        return render(request, self.template_name, {
            **page_context(),
            "form": form,
            "button": button(),
            "public_preview": True,
            "page_title": "Join the Founding School Cohort",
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
        if application.status == Status.WAITING:
            FoundingEvent.objects.create(kind=EventKind.WAITLIST_JOINED)
        notify_new_application(application)
        return HttpResponseRedirect(quote_path(application))


class PricingView(View):
    """The public pricing page: the tiers, the setup fee and the founding perks."""

    def get(self, request):
        FoundingEvent.objects.create(kind=EventKind.PRICING_VIEW)
        return render(request, "founding/pricing.html", {
            **page_context(),
            **price_cards(request.user),
            "public_preview": True,
            "page_title": "Pricing",
        })


def price_cards(user) -> dict:
    """The price page's swipe cards: what is free, what a pass opens, and one
    card per tier. Who is looking decides where a tier card leads: an owner to
    the checkout (always at their own tier), a visitor to sign-up, other staff
    nowhere."""
    from apps.core.roles import Role

    from . import included
    from .models import GoLive
    from .overview import KINDS, TITLES, price_rows
    from .passes import discount_for

    settings = PioneerSettings.load()
    school = getattr(user, "school", None) if user.is_authenticated else None
    go_live = GoLive.objects.filter(school=school).first() if school else None
    discount = discount_for(go_live, settings=settings) if go_live else settings.founding_discount_percent
    if not user.is_authenticated:
        tap = "signup"
    elif school is not None and user.role == Role.SCHOOL_OWNER:
        tap = "checkout"
    else:
        tap = "none"
    titles = [TITLES[kind] for kind in KINDS]
    your_tier = go_live.tier if go_live else None
    cards = [
        {"tier": row.tier, "week": row.cells[0], "prices": list(zip(titles, row.cells))}
        for row in price_rows(discount)
    ]
    # The owner's own tier leads; the rest keep their order.
    cards.sort(key=lambda card: card["tier"].number != your_tier)
    # One button under the cards: a visitor goes to sign-up, an owner who is
    # not live yet to their Go live screen, anyone else gets none.
    go_live_href = go_live_line = None
    if tap == "signup":
        front = button()
        go_live_href, go_live_line = front["href"], front["line"]
    elif tap == "checkout" and go_live is not None and go_live.status in PAYING:
        go_live_href = reverse("founding:go_live")
    return {
        "free_in_setup": included.FREE_IN_SETUP,
        "with_a_pass": included.WITH_A_PASS,
        "same_features_line": included.SAME_FEATURES_LINE,
        "card_discount": discount,
        "card_tap": tap,
        "your_tier": your_tier,
        "hero_price": cards[0]["week"].founding,
        "hero_is_yours": your_tier is not None and tap == "checkout",
        "tier_cards": cards,
        "go_live_href": go_live_href,
        "go_live_line": go_live_line,
    }


#: Go-live statuses that can pick a pass and pay: in setup, lapsed, or paid
#: and waiting for the money to be checked.
PAYING = ("setup", "lapsed", "waiting")


class CheckoutView(View):
    """A plan card on the Me tab, tapped: the checkout for this school.

    Every tier card leads here, but the price is always the school's own tier,
    set by its fees. A live school sees its pass and when it ends. Any other
    school, older or kept free, may pick a pass and pay now.
    """

    template_name = "founding/checkout.html"

    def get(self, request, tier):
        from django.contrib.auth.views import redirect_to_login
        from django.shortcuts import redirect

        from apps.core.roles import Role

        from . import golive
        from .models import GoLiveStatus
        from .passes import passes_for

        user = request.user
        if not user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        school = getattr(user, "school", None)
        if school is None or user.role != Role.SCHOOL_OWNER:
            raise Http404
        go_live = golive.go_live_for_checkout(school)
        if go_live.status == GoLiveStatus.WAITING:
            return redirect(reverse("founding:go_live") + "#pay")
        live = go_live.status == GoLiveStatus.LIVE
        if not live:
            golive.price(go_live)
        return render(request, self.template_name, {
            "go_live": go_live,
            "live": live or go_live.status not in PAYING,
            "paid_until": school.paid_until,
            "tapped": tier,
            "passes": [] if live else passes_for(go_live.term_price, go_live),
            "page_title": "Checkout",
        })


class ChoosePassView(View):
    """The plan picker's choice: a week, a month, a term or three terms.

    The owner of a school that isn't live picks one; its price becomes what to
    transfer, and the Go live screen shows where to send it.
    """

    def post(self, request):
        from django.contrib import messages
        from django.shortcuts import redirect

        from apps.core.navigation import home_url_for
        from apps.core.roles import Role
        from apps.schools.models import SchoolStatus

        from .golive import PassError, choose_pass
        from .models import GoLive

        user = request.user
        if not user.is_authenticated or user.role != Role.SCHOOL_OWNER:
            raise Http404
        school = user.school
        go_live = GoLive.objects.filter(school=school).first() if school else None
        # Not only a school in setup: any school not yet live may pay early.
        if go_live is None or go_live.status not in PAYING:
            return redirect(home_url_for(user))
        if go_live.term_price is None:
            from .golive import price

            price(go_live)
        try:
            choose_pass(go_live, request.POST.get("pass", ""))
        except PassError as error:
            messages.error(request, str(error))
        return redirect(reverse("founding:go_live") + "#pay")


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
        go_near = re.fullmatch(r"g([cr]):(\d+):(\d+)", data)
        go_auto = re.fullmatch(r"l([cu]):(\d+):(\d+)", data)
        if go_near:
            answer = resolve_go_live_near(int(go_near.group(2)), int(go_near.group(3)), confirm=go_near.group(1) == "c")
        elif go_auto:
            answer = resolve_go_live_auto(int(go_auto.group(2)), int(go_auto.group(3)), confirm=go_auto.group(1) == "c")
        elif near:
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


class AgreementView(View):
    """The one-screen agreement the Start setup box links to."""

    def get(self, request):
        return render(request, "founding/agreement.html", {
            **page_context(), "public_preview": True, "page_title": "What schools in the Founding School Cohort agree to",
        })


class GoLiveView(View):
    """A Start setup school's Go live screen: its tier, what is due now, and
    where to pay. Its owner only. A live school is sent home."""

    template_name = "founding/go_live.html"

    def get(self, request):
        from django.contrib.auth.views import redirect_to_login
        from django.shortcuts import redirect

        from apps.core.navigation import home_url_for
        from apps.core.roles import Role
        from apps.schools.models import SchoolStatus

        from .golive import price
        from .models import GoLive, GoLiveStatus
        from .places import places_left
        from .services import bank_details, cohort_closed

        user = request.user
        if not user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        school = getattr(user, "school", None)
        go_live = GoLive.objects.filter(school=school).first() if school else None
        if go_live is None or go_live.status not in PAYING:
            return redirect(home_url_for(user))
        if user.role != Role.SCHOOL_OWNER:
            return redirect(home_url_for(user))
        price(go_live)
        settings = PioneerSettings.load()
        from . import passes
        from .passes import passes_for

        # The screen is four steps: import, pick a pass, transfer, live. The
        # current one is open; ?step=pass reopens the pick to change it.
        # Priced: imported, or a school from before passes (first tier if empty).
        imported = bool(go_live.term_price)
        picking = request.GET.get("step") == "pass"
        if not imported:
            step = 1
        elif not go_live.pass_kind or picking:
            step = 2
        elif go_live.status == GoLiveStatus.WAITING:
            step = 4
        else:
            step = 3
        found = passes_for(go_live.term_price, go_live)
        return render(request, self.template_name, {
            "step": step,
            # The school's own starting price: its tier's week pass.
            "own_from": found[0] if found else None,
            "founding_discount": passes.discount_for(go_live, settings=settings) if found else 0,
            "imported": imported,
            "passes": found,
            "renewing": go_live.status == GoLiveStatus.LAPSED,
            "needs_place": go_live.status != GoLiveStatus.LAPSED and not go_live.joined_before_passes,
            "saved_name": request.GET.get("saved") == "1",
            "go_live": go_live,
            "bank": bank_details(settings),
            "places_left": places_left(settings),
            "closed": cohort_closed(settings=settings),
            "next_opens": settings.next_cohort_opens_on,
            "refund_line": config.PASS_REFUND_LINE,
            "page_title": "Go live",
        })

    def post(self, request):
        """Save the name on the bank account the pass will be paid from."""
        from django.shortcuts import redirect

        from apps.core.roles import Role
        from apps.schools.models import SchoolStatus

        from .models import GoLive, GoLiveStatus

        user = request.user
        school = getattr(user, "school", None) if user.is_authenticated else None
        go_live = GoLive.objects.filter(school=school).first() if school else None
        if (
            go_live is None or user.role != Role.SCHOOL_OWNER or go_live.status not in PAYING
        ):
            return self.get(request)
        name = " ".join(request.POST.get("paying_account_name", "").split())[:160]
        go_live.paying_account_name = name
        go_live.save(update_fields=["paying_account_name"])
        return redirect(reverse("founding:go_live") + "?saved=1")
