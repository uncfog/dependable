"""Signing a parent in with a code SchoolCord shows on the screen, and keeping them in.

No SMS or WhatsApp is sent: SchoolCord itself makes the six-digit code and shows it
on the sign-in screen, and the parent types it back. That confirms a person is
there, but not that they hold the phone, so the number is never proof on its own.
What an account's children are shown to is decided by the device check below: a
browser sees them only after it has passed the "Is this your child?" step (the last
three digits of the number the school has on file) for that account.

A parent's session lives under its own key. It never touches Django's signed-in
user, so a parent can never be mistaken for staff, and a member of staff signed in
on the same browser stays exactly who they were.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.utils import timezone

from apps.core.ratelimit import HOUR, MINUTE, Limit, client_ip
from apps.students.validators import normalise_phone

from .models import ParentAccount, ParentDevice, SignInCode

SESSION_KEY = "parent_account_id"
CODE_LIFETIME = timedelta(minutes=10)
MAX_TRIES = 5

#: Codes made for one number, and from one address.
SEND_PHONE = Limit("parent-code-phone", 5, HOUR)
SEND_CLIENT = Limit("parent-code-client", 30, HOUR)
#: Wrong codes, wrong last digits and pay-code look-ups.
VERIFY_PHONE = Limit("parent-verify-phone", 10, 15 * MINUTE)
CHECK_CHILD = Limit("parent-check-child", 5, HOUR)
CHECK_PARENT = Limit("parent-check-parent", 15, HOUR)
FIND_CLIENT = Limit("parent-find-client", 40, HOUR)
PAYCODE_CLIENT = Limit("parent-paycode-client", 30, HOUR)
#: Pay-code look-ups from one visit (session), and for one phone number once the
#: parent has given it: an address can be changed, these are harder to.
PAYCODE_SESSION = Limit("parent-paycode-session", 10, 15 * MINUTE)
PAYCODE_PHONE = Limit("parent-paycode-phone", 15, HOUR)
#: Phone-and-first-name look-ups for one number: the number is what a stranger
#: might know, so guessing names against it is held tighter than the code limits.
FIND_PHONE = Limit("parent-find-phone", 8, HOUR)
#: "Ask the school to add my number" requests, by number and by address: each one
#: lands on a bursar's list, so a few an hour is plenty for a real parent.
ASK_PHONE = Limit("parent-ask-phone", 3, HOUR)
ASK_CLIENT = Limit("parent-ask-client", 10, HOUR)
#: "I've made the transfer" reports, by phone and by address.
REPORT_PHONE = Limit("parent-report-phone", 10, HOUR)
REPORT_CLIENT = Limit("parent-report-client", 40, HOUR)


class SignInError(Exception):
    """Refused. The message is for the parent."""


def valid_phone(value: str) -> str:
    """The local form of a Nigerian mobile number, or ``""``."""
    phone = normalise_phone(value)
    if len(phone) == 10 and not phone.startswith("0"):
        phone = "0" + phone
    if len(phone) != 11 or not phone.startswith("0"):
        return ""
    return phone


def send_code(request, phone: str) -> str:
    """A new code for ``phone``, which the sign-in screen shows. Older codes end."""
    if not (SEND_PHONE.allow(phone) and SEND_CLIENT.allow(client_ip(request))):
        raise SignInError("Too many codes asked for. Wait an hour and try again.")
    code = f"{secrets.randbelow(1_000_000):06d}"
    now = timezone.now()
    SignInCode.objects.filter(phone=phone, used_at__isnull=True).update(used_at=now)
    SignInCode.objects.create(
        phone=phone, code_hash=make_password(code), expires_at=now + CODE_LIFETIME
    )
    return code


def check_code(phone: str, code: str) -> ParentAccount:
    """The parent behind ``phone``, if ``code`` is the live one. Made on first sign-in."""
    if VERIFY_PHONE.is_exhausted(phone):
        raise SignInError("Too many wrong codes. Wait 15 minutes, then ask for a new one.")
    row = SignInCode.objects.filter(phone=phone, used_at__isnull=True).first()
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    if row is None or not row.is_live:
        raise SignInError("That code has expired. Ask for a new one.")
    row.attempts += 1
    if row.attempts > MAX_TRIES:
        row.used_at = timezone.now()
        row.save(update_fields=["attempts", "used_at"])
        raise SignInError("Too many wrong codes. Ask for a new one.")
    if len(code) != 6 or not check_password(code, row.code_hash):
        row.save(update_fields=["attempts"])
        VERIFY_PHONE.hit(phone)
        raise SignInError("That code is not right. Check it and try again.")
    row.used_at = timezone.now()
    row.save(update_fields=["attempts", "used_at"])
    VERIFY_PHONE.clear(phone)
    parent, _ = ParentAccount.objects.get_or_create(phone=phone)
    if not parent.is_active:
        raise SignInError("This number can't sign in. Ask your child's school.")
    return parent


def sign_in(request, parent: ParentAccount) -> None:
    # A new session id, so a session fixed before sign-in is worth nothing after it.
    request.session.cycle_key()
    request.session[SESSION_KEY] = parent.pk
    parent.last_signed_in_at = timezone.now()
    parent.save(update_fields=["last_signed_in_at", "updated_at"])


def sign_out(request) -> None:
    for key in list(request.session.keys()):
        if key.startswith("parent_"):
            del request.session[key]
    request.session.cycle_key()


def current_parent(request) -> ParentAccount | None:
    pk = request.session.get(SESSION_KEY)
    if not pk:
        return None
    parent = ParentAccount.objects.filter(pk=pk, is_active=True).first()
    if parent is None:
        request.session.pop(SESSION_KEY, None)
    return parent


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(str(a), str(b))


# ---------------------------------------------------------------------------
# Devices: a browser that passed the child check may see the account's children
# ---------------------------------------------------------------------------

DEVICE_COOKIE = "sc_parent_device"
DEVICE_SALT = "parents.device"
DEVICE_AGE = 365 * 24 * 3600


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def device_trusted(request, parent: ParentAccount) -> bool:
    raw = request.get_signed_cookie(DEVICE_COOKIE, default="", salt=DEVICE_SALT)
    pk, _, token = raw.partition(":")
    if not (pk.isdigit() and token):
        return False
    device = ParentDevice.objects.filter(pk=int(pk), parent=parent, ended_at__isnull=True).first()
    if device is None or not same(device.token_hash, _hash(token)):
        return False
    if timezone.now() - device.last_seen_at > timedelta(hours=1):
        device.last_seen_at = timezone.now()
        device.save(update_fields=["last_seen_at"])
    return True


def trust_device(response, parent: ParentAccount) -> None:
    """Remember this browser for ``parent``. Call only after the child check passed."""
    token = secrets.token_urlsafe(32)
    device = ParentDevice.objects.create(parent=parent, token_hash=_hash(token))
    response.set_signed_cookie(
        DEVICE_COOKIE, f"{device.pk}:{token}", salt=DEVICE_SALT, max_age=DEVICE_AGE,
        httponly=True, samesite="Lax", secure=settings.SESSION_COOKIE_SECURE,
    )
