"""Where "Need help?" goes.

SchoolCord's own support line is one WhatsApp number. The platform owner sets
it in their account settings (stored on Pioneer settings); blank, the built-in
number in ``branding`` is used. Support is always open: there are no days or
hours. On a parent's page, once their school is known, help goes to the school
instead, at the school's contact phone.

Nothing personal goes into a link: the prefilled text names the page and, for a
signed-in user, their own school, never a child or an amount.
"""

from __future__ import annotations

from urllib.parse import quote as urlquote

from .branding import SUPPORT_WHATSAPP_URL

DEFAULT_NUMBER = SUPPORT_WHATSAPP_URL.rsplit("/", 1)[-1]


def whatsapp_digits(phone: str) -> str:
    """A phone number as wa.me wants it: digits only, Nigerian numbers with 234.

    "0803 123 4567" -> "2348031234567". Returns "" for something that is not a
    phone number.
    """
    digits = "".join(c for c in (phone or "") if c.isdigit())
    if len(digits) == 11 and digits.startswith("0"):
        digits = "234" + digits[1:]
    return digits if 10 <= len(digits) <= 15 else ""


def support_number() -> str:
    """SchoolCord's support WhatsApp number, digits only."""
    from apps.founding.models import PioneerSettings

    try:
        saved = PioneerSettings.objects.filter(pk=1).values_list("support_whatsapp_number", flat=True).first()
    except Exception:  # no table yet (a fresh database mid-migrate)
        saved = None
    return whatsapp_digits(saved or "") or DEFAULT_NUMBER


def display(number: str) -> str:
    """"2348135513401" -> "0813 551 3401", for reading."""
    local = "0" + number[3:] if number.startswith("234") and len(number) == 13 else number
    return f"{local[:4]} {local[4:7]} {local[7:]}" if len(local) == 11 else local


def wa_url(number: str, text: str = "") -> str:
    url = f"https://wa.me/{number}"
    return url + ("?text=" + urlquote(text) if text else "")


def support_url(text: str = "") -> str:
    return wa_url(support_number(), text)


def school_help_url(school, text: str = "") -> str:
    """The school's own WhatsApp, or "" if it has no usable contact phone."""
    number = whatsapp_digits(getattr(school, "contact_phone", "") or "")
    return wa_url(number, text) if number else ""


def help_url(school=None, page: str = "") -> str:
    """Where a public or parent page's "Need help?" goes."""
    if school and hasattr(school, "contact_phone"):
        url = school_help_url(school, f"Hello {school.name}, I need help with paying school fees.")
        if url:
            return url
    return support_url(f"Hello SchoolCord, I need help{' with ' + page if page else ''}.")


def signed_in_help(user) -> dict:
    """The Help and support card in account settings."""
    school = getattr(user, "school", None)
    number = support_number()
    text = "Hello SchoolCord, I need help."
    if school is not None:
        text = f"Hello SchoolCord, I need help. School: {school.name}."
    return {"number": number, "display": display(number), "url": wa_url(number, text)}
