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

from apps.core.branding import branding
from apps.core.emails import _site
from apps.core.templatetags.money import naira

from .services import page_context

logger = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org"


# --- Telegram ------------------------------------------------------------


def telegram_configured() -> bool:
    return bool(settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_CHAT_ID)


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
    payload = {"chat_id": settings.TELEGRAM_CHAT_ID, "text": text, "disable_web_page_preview": True}
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": buttons}
    result = telegram_call("sendMessage", payload)
    return bool(result and result.get("ok"))


# --- Email ---------------------------------------------------------------


def _owner_email() -> str:
    return settings.FOUNDING_NOTIFY_EMAIL or settings.PLATFORM_OWNER_EMAIL


def _context(application) -> dict:
    context = {**branding(), **page_context(), "application": application}
    site = _site()
    if site:
        origin, host = site
        context.update(
            site_url=origin, protocol=urlsplit(origin).scheme, domain=host,
            admin_url=origin + reverse("admin:founding_foundingapplication_change", args=[application.pk]),
        )
    return context


def send_applicant_email(application) -> bool:
    """The applicant's quote, the same as the thank-you page."""
    context = _context(application)
    try:
        message = EmailMultiAlternatives(
            subject=(
                "You're on the SchoolCord waitlist" if application.waitlist
                else f"Your SchoolCord quote: {naira(application.quote_price)} a term"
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
    return (
        f"New Pioneer application{' (WAITLIST)' if application.waitlist else ''}\n"
        f"{application.school_name} ({application.area})\n"
        f"{application.contact_name}, {application.get_role_display()}\n"
        f"WhatsApp {application.whatsapp} · {application.email}\n"
        f"{application.students} students × {naira(application.average_fee)} = {naira(application.fees_per_term)} a term\n"
        f"Tier {application.tier}: {naira(application.quote_price)} a term, slot fee {naira(application.quote_slot_fee)}\n"
        f"Pays from: {application.paying_account_name}\n"
        f"Setup call: {'yes' if application.can_do_setup_call else 'no'} · "
        f"Alert email: {'yes' if application.has_alert_email_access else 'no'}\n"
        f"Start: {application.start_term}"
    )


def notify_new_application(application) -> None:
    """Everything that should happen after a school applies."""
    send_applicant_email(application)
    send_owner_email(application)
    send_telegram(application_summary(application))

