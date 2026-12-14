"""Signing a parent in with a code sent to their phone, and keeping them signed in.

The code goes out through the same provider layer as every other SMS (see
:mod:`apps.messaging.providers`), under the platform's own Sender ID, because a
parent signing in is not yet anybody's school. While ``MESSAGING_PROVIDER`` is
``console`` nothing leaves the platform and the code is written to the log; with
``DEBUG`` on it is also shown on the page, so the flow can be tried locally.

A parent's session lives under its own key. It never touches Django's signed-in
user, so a parent can never be mistaken for staff, and a member of staff signed in
on the same browser stays exactly who they were.
"""

from __future__ import annotations

import hmac
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.utils import timezone

from apps.core.ratelimit import HOUR, MINUTE, Limit, client_ip
from apps.students.validators import normalise_phone

from .models import ParentAccount, SignInCode

log = logging.getLogger("schoolcord.parents")

SESSION_KEY = "parent_account_id"
CODE_LIFETIME = timedelta(minutes=10)
MAX_TRIES = 5

#: Codes sent to one number, and from one address. SMS costs the platform money.
SEND_PHONE = Limit("parent-code-phone", 5, HOUR)
SEND_CLIENT = Limit("parent-code-client", 30, HOUR)
#: Wrong codes, wrong last digits and pay-code look-ups.
VERIFY_PHONE = Limit("parent-verify-phone", 10, 15 * MINUTE)
CHECK_CHILD = Limit("parent-check-child", 5, HOUR)
CHECK_PARENT = Limit("parent-check-parent", 15, HOUR)
FIND_CLIENT = Limit("parent-find-client", 40, HOUR)
PAYCODE_CLIENT = Limit("parent-paycode-client", 30, HOUR)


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
    """Text a new code to ``phone``. Returns the code, which only DEBUG shows."""
    if not (SEND_PHONE.allow(phone) and SEND_CLIENT.allow(client_ip(request))):
        raise SignInError("Too many codes asked for. Wait an hour and try again.")
    code = f"{secrets.randbelow(1_000_000):06d}"
    now = timezone.now()
    SignInCode.objects.filter(phone=phone, used_at__isnull=True).update(used_at=now)
    SignInCode.objects.create(
        phone=phone, code_hash=make_password(code), expires_at=now + CODE_LIFETIME
    )
    _deliver(phone, f"Your SCHOOLCORD code is {code}. It expires in 10 minutes. "
                    "Don't share it with anyone.")
    return code


def _deliver(phone: str, text: str) -> None:
    from apps.messaging.providers import MessagePurpose, SenderIdentity, get_provider

    identity = SenderIdentity(
        sender_id=getattr(settings, "PARENT_SMS_SENDER_ID", "SCHOOLCORD"),
        school_name="SCHOOLCORD",
    )
    try:
        provider = get_provider(identity=identity)
        result = provider.send(
            phone, text, "sms", purpose=MessagePurpose.TRANSACTIONAL
        )
    except Exception:  # a gateway is a network call; the parent sees a plain refusal
        log.exception("Sending a parent sign-in code failed")
        raise SignInError("We couldn't send the code just now. Try again in a minute.")
    if not result.ok:
        log.warning("Parent sign-in code refused by the gateway: %s", result.error)
        raise SignInError("We couldn't send the code to that number. Check it and try again.")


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
        raise SignInError("That code is not right. Check the SMS and try again.")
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
