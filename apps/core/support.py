"""Help and support: in every signed-in user's account settings, nowhere else.

Three ways to reach SchoolCord: live chat (a Tawk.to direct chat link, opened in
a new tab, so no outside script runs in the app), WhatsApp and email. The
platform owner sets all three in their account settings (stored on Pioneer
settings); a blank WhatsApp number uses the built-in one in ``branding``, and
with no chat link there is no live chat row. Support is always open: there are
no days or hours. Public and parent pages have no help button: parents ask
their school.

Nothing personal goes into a link: the prefilled text names the user's own
school at most, never a child or an amount.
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


def _saved(field: str) -> str:
    from apps.founding.models import PioneerSettings

    try:
        return PioneerSettings.objects.filter(pk=1).values_list(field, flat=True).first() or ""
    except Exception:  # no table yet (a fresh database mid-migrate)
        return ""


def support_email() -> str:
    from .branding import CONTACT_EMAIL

    return _saved("support_email") or CONTACT_EMAIL


def live_chat_url() -> str:
    return _saved("live_chat_url")


def signed_in_help(user) -> dict:
    """The Help and support card in account settings."""
    from urllib.parse import urlencode

    school = getattr(user, "school", None)
    number = support_number()
    text = "Hello SchoolCord, I need help."
    if school is not None:
        text = f"Hello SchoolCord, I need help. School: {school.name}."
    email = support_email()
    subject = f"Help: {school.name}" if school is not None else "Help"
    return {
        "number": number, "display": display(number), "url": wa_url(number, text),
        "email": email, "mailto": f"mailto:{email}?" + urlencode({"subject": subject}).replace("+", "%20"),
        "chat_url": live_chat_url(),
    }
