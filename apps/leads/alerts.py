"""Tell the team when someone finishes the landing page's chat.

A chat is finished when the visitor has answered every question and left a
number or email address -- that is the only time ``ChatView`` saves one. The
alert goes to ``settings.LEAD_ALERT_EMAILS`` (hello@theschoolcord.com unless
the environment says otherwise) so someone can follow up.

Best effort, like the platform's other mail (see apps/core/emails.py): the
enquiry is already saved and listed under Platform > Enquiries, so a mail
failure is logged and swallowed rather than shown to the visitor.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.core.mail import EmailMessage
from django.template.loader import render_to_string
from django.urls import reverse

from apps.core.branding import branding
from apps.core.emails import _site

from .models import ReachBy

logger = logging.getLogger(__name__)


def send_chat_alert(enquiry) -> bool:
    """Email the team one finished chat. Returns ``True`` if it was handed to
    the mail backend. Never raises."""
    recipients = list(getattr(settings, "LEAD_ALERT_EMAILS", []) or [])
    if not recipients:
        return False

    site = _site()
    context = {
        **branding(),
        "enquiry": enquiry,
        # A link back to the list is a nicety; without PUBLIC_BASE_URL the
        # alert still goes, just without it.
        "enquiries_url": (site[0] + reverse("leads:platform")) if site else "",
    }
    # Replying to the alert writes straight to a visitor who left an email.
    reply_to = [enquiry.contact] if enquiry.reach_by == ReachBy.EMAIL else None

    try:
        EmailMessage(
            subject=(
                f"New chat enquiry: {enquiry.get_who_display()} at {enquiry.school} "
                f"({enquiry.get_reach_by_display()} {enquiry.contact})"
            )[:200],
            body=render_to_string("email/chat_alert.txt", context),
            to=recipients,
            reply_to=reply_to,
        ).send()
    except Exception:
        logger.exception("Chat enquiry alert for enquiry %s could not be sent", enquiry.pk)
        return False
    return True
