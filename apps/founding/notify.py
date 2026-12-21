"""Telling people about founding applications: the applicant's quote by email,
and you by email and Telegram.

Best effort, like the rest of the platform's mail (see apps/core/emails.py): the
application is already saved when these run, so a failure is logged and
swallowed rather than turned into an error page.

Credentials come from settings, which read them from the environment:
``TELEGRAM_BOT_TOKEN``, ``TELEGRAM_CHAT_ID`` and ``FOUNDING_NOTIFY_EMAIL`` (or
``PLATFORM_OWNER_EMAIL``). Unset, each channel is skipped and logged.
"""

from __future__ import annotations

import json
import logging
import urllib.request
from urllib.parse import urlsplit

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from apps.core.branding import branding
from apps.core.emails import _site
from apps.core.templatetags.money import naira

from . import config
from .alerts import LAGOS
from .models import Status
from .services import page_context
from .tokens import quote_path

logger = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org"


# --- Telegram ------------------------------------------------------------


def telegram_chat_id() -> str:
    """Pioneer settings' chat id if filled in, else the TELEGRAM_CHAT_ID variable."""
    from .models import PioneerSettings

    return (PioneerSettings.load().telegram_chat_id or "").strip() or str(settings.TELEGRAM_CHAT_ID or "")


def telegram_configured() -> bool:
    return bool(settings.TELEGRAM_BOT_TOKEN and telegram_chat_id())


def telegram_call(method: str, payload: dict) -> dict | None:
    """Call the Bot API. Returns its JSON, or None if unset or it failed."""
    if not settings.TELEGRAM_BOT_TOKEN:
        logger.info("Telegram %s skipped: TELEGRAM_BOT_TOKEN is not set.", method)
        return None
    request = urllib.request.Request(
        f"{TELEGRAM_API}/bot{settings.TELEGRAM_BOT_TOKEN}/{method}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            return json.loads(response.read().decode())
    except Exception:
        # The token is in the URL, so log the method only, never the exception text.
        logger.error("Telegram %s failed.", method)
        return None


def send_telegram(text: str, buttons: list[list[dict]] | None = None) -> bool:
    """Send ``text`` to your chat, with inline buttons if given."""
    if not telegram_configured():
        logger.info("Telegram message skipped: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is not set.")
        return False
    payload = {"chat_id": telegram_chat_id(), "text": text, "disable_web_page_preview": True}
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": buttons}
    result = telegram_call("sendMessage", payload)
    return bool(result and result.get("ok"))


# --- Email ---------------------------------------------------------------


def _owner_email() -> str:
    return settings.FOUNDING_NOTIFY_EMAIL or settings.PLATFORM_OWNER_EMAIL


def _context(application) -> dict:
    context = {**branding(), **page_context(price_lock=application.price_lock), "application": application}
    site = _site()
    if site:
        origin, host = site
        context.update(
            site_url=origin, protocol=urlsplit(origin).scheme, domain=host,
            admin_url=origin + reverse("admin:founding_pioneerapplication_change", args=[application.pk]),
            quote_url=origin + quote_path(application),
        )
    return context


def send_applicant_email(application) -> bool:
    """The applicant's quote, the same as the quote page. Only if they gave an email."""
    if not application.email:
        return False
    context = _context(application)
    try:
        message = EmailMultiAlternatives(
            subject=(
                "You're on the SchoolCord waiting list" if application.status == Status.WAITING
                else f"Your SchoolCord quote: {naira(application.term_price)} a term"
            ),
            body=render_to_string("founding/email/quote.txt", context),
            to=[application.email],
        )
        if "domain" in context:
            message.attach_alternative(render_to_string("founding/email/quote.html", context), "text/html")
        message.send()
    except Exception:
        logger.exception("Founding quote email for application %s could not be sent", application.pk)
        return False
    return True


def send_owner_email(application) -> bool:
    to = _owner_email()
    if not to:
        logger.warning("New founding application %s: no FOUNDING_NOTIFY_EMAIL or PLATFORM_OWNER_EMAIL to tell.", application.pk)
        return False
    try:
        EmailMultiAlternatives(
            subject=f"New Pioneer application: {application.school_name}",
            body=render_to_string("founding/email/owner_new.txt", _context(application)),
            to=[to],
        ).send()
    except Exception:
        logger.exception("Owner email for founding application %s could not be sent", application.pk)
        return False
    return True


def application_summary(application) -> str:
    """The Telegram line for a new application: school, tier, quote and phone."""
    waiting = application.status == Status.WAITING
    return (
        f"New Pioneer application{' (WAITING LIST)' if waiting else ''}\n"
        f"{application.school_name} ({application.location})\n"
        f"Tier {application.tier}: {naira(application.term_price)} a term, slot fee {naira(application.slot_fee)}\n"
        f"{application.contact_name} · {application.phone}"
        f"{' · ' + application.email if application.email else ''}\n"
        f"{application.number_of_students} students × {naira(application.average_fee_per_student)} = "
        f"{naira(application.fees_per_term)} a term"
    )


def notify_new_application(application) -> None:
    """Everything that should happen after a school applies."""
    send_applicant_email(application)
    send_owner_email(application)
    send_telegram(application_summary(application))


# --- Slot payments ------------------------------------------------------


def _alert_line(alert) -> str:
    when = timezone.localtime(alert.occurred_at, LAGOS) if alert.occurred_at else None
    stamp = when.strftime("%-d %b %Y, %H:%M") if when and alert.has_time else (when.strftime("%-d %b %Y") if when else "?")
    return f"{naira(alert.amount)} from {alert.sender_name} on {stamp}"


def send_near_match(alert, candidate) -> bool:
    """Ask you whether a near-match payment is this school's slot fee."""
    if candidate.go_live is not None:
        return send_go_live_near(alert, candidate)
    application = candidate.application
    reasons = []
    if candidate.score < config.CLEAR_NAME_SCORE:
        reasons.append(f"name {round(candidate.score * 100)}% alike")
    if candidate.late:
        reasons.append("paid after the quote expired")
    if not reasons:
        reasons.append("more than one school could match")
    text = (
        "Is this a slot fee?\n"
        f"Alert #{alert.pk}: {_alert_line(alert)}\n"
        f"Application: {application.school_name} ({application.contact_name})\n"
        f"Names tried: {' / '.join(application.payer_names)}\n"
        f"Slot fee {naira(application.slot_fee)} · quote valid until "
        f"{timezone.localtime(application.quote_valid_until, LAGOS):%-d %b %Y}\n"
        f"Why I'm asking: {', '.join(reasons)}"
    )
    buttons = [[
        {"text": "✅ Confirm", "callback_data": f"fc:{alert.pk}:{application.pk}"},
        {"text": "❌ Reject", "callback_data": f"fr:{alert.pk}:{application.pk}"},
    ]]
    return send_telegram(text, buttons)


def send_slot_paid(application, alert, full: bool = False) -> bool:
    """A clear match: the slot is marked paid. One tap confirms it or undoes it."""
    from .places import places_left

    if full:
        return send_telegram(
            f"Slot fee paid, but no place left: {application.school_name}\n"
            f"Alert #{alert.pk}: {_alert_line(alert)}\n"
            f"They are on the waiting list. Refund the slot fee in full."
        )

    buttons = [[
        {"text": "✅ Looks right", "callback_data": f"ac:{alert.pk}:{application.pk}"},
        {"text": "↩️ Not theirs", "callback_data": f"au:{alert.pk}:{application.pk}"},
    ]]
    return send_telegram(
        f"Slot paid: {application.school_name}\n"
        f"Alert #{alert.pk}: {_alert_line(alert)}\n"
        f"Next: approve it in the admin to create the school.\n"
        f"Places left: {places_left()}",
        buttons,
    )


# --- Start setup: going live --------------------------------------------


def _reasons(candidate) -> str:
    reasons = []
    if candidate.score < config.CLEAR_NAME_SCORE:
        reasons.append(f"name {round(candidate.score * 100)}% alike")
    if candidate.late:
        reasons.append("paid after the price expired")
    if not reasons:
        reasons.append("more than one school could match")
    return ", ".join(reasons)


def send_go_live_near(alert, candidate) -> bool:
    """Ask you whether a near-match payment is this school's go-live payment."""
    go_live = candidate.go_live
    text = (
        "Is this a go-live payment?\n"
        f"Alert #{alert.pk}: {_alert_line(alert)}\n"
        f"School (Start setup): {go_live.school.name}\n"
        f"Names tried: {' / '.join(go_live.payer_names)}\n"
        f"Due {naira(go_live.due)}{' (' + go_live.get_pass_kind_display() + ' pass)' if go_live.pass_kind else ''} · price valid until "
        f"{timezone.localtime(go_live.price_valid_until, LAGOS):%-d %b %Y}\n"
        f"Why I'm asking: {_reasons(candidate)}"
    )
    buttons = [[
        {"text": "✅ Confirm: go live", "callback_data": f"gc:{alert.pk}:{go_live.pk}"},
        {"text": "❌ Reject", "callback_data": f"gr:{alert.pk}:{go_live.pk}"},
    ]]
    return send_telegram(text, buttons)


def send_go_live(go_live, alert, *, full: bool) -> bool:
    """A school went live (or paid with no place left). One tap undoes a wrong match."""
    from .places import places_left

    line = f"Alert #{alert.pk}: {_alert_line(alert)}\n" if alert is not None else ""
    if full:
        return send_telegram(
            f"Paid to go live, but no place left: {go_live.school.name}\n{line}"
            f"It stays in setup. Refund {naira(go_live.due)} in full."
        )
    buttons = None
    if alert is not None:
        buttons = [[
            {"text": "✅ Looks right", "callback_data": f"lc:{alert.pk}:{go_live.pk}"},
            {"text": "↩️ Not theirs", "callback_data": f"lu:{alert.pk}:{go_live.pk}"},
        ]]
    return send_telegram(
        f"Live: {go_live.school.name} (Start setup)\n{line}"
        f"Tier {go_live.tier}: {naira(go_live.term_price)} a term, {go_live.students} students\n"
        + (f"{go_live.get_pass_kind_display()} pass: {naira(go_live.due)}\n" if go_live.pass_kind else "")
        + f"Places left: {places_left()}",
        buttons,
    )


def _live_email_body(go_live, link: str) -> str:
    if go_live.pass_kind:
        until = go_live.school.paid_until
        return (
            f"Your payment of {naira(go_live.due)} has arrived and {go_live.school.name} is live.\n\n"
            f"{go_live.get_pass_kind_display()} pass"
            + (f", until {timezone.localtime(until, LAGOS):%-d %B %Y}" if until else "")
            + ".\nYou can now see and confirm parents' payments, record payments and send receipts.\n"
            + (f"\n{link}\n" if link else "")
        )
    return (
        f"Your payment of {naira(go_live.slot_fee)} has arrived and {go_live.school.name} is live.\n\n"
        "You can now take fees from parents, send receipts and send reminders.\n"
        f"Your price, {naira(go_live.term_price)} a term, is held for {go_live.price_hold_terms} terms. "
        f"The {naira(go_live.slot_fee)} comes off your first term.\n"
        + (f"\n{link}\n" if link else "")
    )


def send_live_email(go_live) -> bool:
    """Tell the school it is live. Best effort."""
    to = go_live.school.contact_email
    if not to:
        return False
    site = _site()
    link = (site[0] + reverse("core:dashboard")) if site else ""
    try:
        EmailMultiAlternatives(
            subject=f"{go_live.school.name} is live on SchoolCord",
            body=_live_email_body(go_live, link),
            to=[to],
        ).send()
    except Exception:
        logger.exception("Live email for go-live %s could not be sent", go_live.pk)
        return False
    return True
