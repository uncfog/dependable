"""Asking the bank whose account a number is: Korapay's account resolve.

A school types where parents pay. Before this, nothing checked it -- the account
name was whatever the owner wrote. Now SchoolCord asks Korapay, which asks the
bank (NIBSS name enquiry), and the name the bank gives back is what is saved and
what parents see. A school whose account the bank confirms is verified at once.

    POST https://api.korapay.com/merchant/api/v1/misc/banks/resolve
    Authorization: Bearer <KORAPAY_SECRET_KEY>
    {"bank": "058", "account": "0123456789", "currency": "NGN"}

Bank codes come from Korapay's own list (``misc/banks?countryCode=NG``), cached
for a day, with the CBN codes of the common banks built in for when the list
cannot be fetched.

Every failure becomes a :class:`Lookup` rather than an exception, so a slow or
missing provider can never break a school saving its details. ``unavailable``
means "could not ask" (no key, timeout, provider fault): the details are kept and
the platform owner confirms them by hand. ``not_found`` means the bank said no.

The secret key is never logged, and an account number is only ever logged by its
last four digits.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from dataclasses import dataclass

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

BASE_URL = "https://api.korapay.com/merchant/api/v1"
TIMEOUT_SECONDS = 8
BANKS_CACHE_KEY = "korapay:banks:ng"
BANKS_CACHE_SECONDS = 24 * 60 * 60

FOUND = "found"
NOT_FOUND = "not_found"
UNAVAILABLE = "unavailable"

#: CBN codes for the banks the Where parents pay screen offers as buttons, and a
#: few more that schools commonly use. Korapay's list wins when it can be read.
BUILT_IN_CODES = {
    "access": "044",
    "access bank": "044",
    "first bank": "011",
    "first bank of nigeria": "011",
    "firstbank": "011",
    "gtbank": "058",
    "gtb": "058",
    "guaranty trust bank": "058",
    "wema": "035",
    "wema bank": "035",
    "zenith": "057",
    "zenith bank": "057",
    "uba": "033",
    "united bank for africa": "033",
    "fidelity": "070",
    "fidelity bank": "070",
    "union bank": "032",
    "sterling": "232",
    "sterling bank": "232",
    "stanbic": "221",
    "stanbic ibtc": "221",
    "fcmb": "214",
    "ecobank": "050",
    "polaris": "076",
    "keystone": "082",
    "unity bank": "215",
    "opay": "999992",
    "palmpay": "999991",
    "moniepoint": "50515",
    "kuda": "50211",
}


@dataclass(frozen=True)
class Lookup:
    status: str
    account_name: str = ""
    message: str = ""

    @property
    def found(self) -> bool:
        return self.status == FOUND


def is_configured() -> bool:
    return bool(getattr(settings, "KORAPAY_SECRET_KEY", ""))


def _tail(number: str) -> str:
    return f"…{number[-4:]}" if number else ""


def _key(name: str) -> str:
    """How bank names are compared: lower case, no punctuation, no "plc"."""
    name = re.sub(r"[^a-z0-9 ]", " ", (name or "").lower())
    name = re.sub(r"\b(plc|limited|ltd|nigeria|mfb|microfinance)\b", " ", name)
    return " ".join(name.split())


def _request(method: str, path: str, payload: dict | None = None) -> dict:
    """One call to Korapay. Raises ``urllib`` errors; the callers turn them into Lookups."""
    request = urllib.request.Request(
        f"{BASE_URL}/{path}",
        data=json.dumps(payload).encode("utf-8") if payload is not None else None,
        headers={
            "Authorization": f"Bearer {settings.KORAPAY_SECRET_KEY}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method=method,
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        return json.loads(response.read().decode("utf-8", errors="replace") or "{}")


def bank_codes() -> dict[str, str]:
    """``{normalised name: code}``: Korapay's list when it can be read, else the built-in one."""
    codes = cache.get(BANKS_CACHE_KEY)
    if codes is not None:
        return codes
    codes = {_key(name): code for name, code in BUILT_IN_CODES.items()}
    if is_configured():
        try:
            body = _request("GET", "misc/banks?countryCode=NG")
            for bank in body.get("data") or []:
                name, code = bank.get("name"), bank.get("code")
                if name and code:
                    codes[_key(name)] = str(code)
            cache.set(BANKS_CACHE_KEY, codes, BANKS_CACHE_SECONDS)
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
            logger.warning("Korapay bank list unavailable: %s", type(exc).__name__)
            # The built-in codes for a while, so each look-up does not wait on
            # a list that is not coming.
            cache.set(BANKS_CACHE_KEY, codes, 10 * 60)
    return codes


def code_for(bank_name: str) -> str:
    """The bank's code, matching the name as a school might type it."""
    wanted = _key(bank_name)
    if not wanted:
        return ""
    codes = bank_codes()
    if wanted in codes:
        return codes[wanted]
    # "GTBank" against "Guaranty Trust Bank", "Opay" against "OPay Digital Services".
    for name, code in codes.items():
        if name.startswith(wanted + " ") or wanted.startswith(name + " "):
            return code
    return ""


def resolve(bank_name: str, account_number: str) -> Lookup:
    """Ask the bank whose account this is."""
    number = re.sub(r"\D", "", account_number or "")
    if len(number) != 10:
        return Lookup(NOT_FOUND, message="An account number is 10 digits.")
    if not is_configured():
        return Lookup(UNAVAILABLE, message="Account checks are not switched on yet.")
    code = code_for(bank_name)
    if not code:
        return Lookup(
            UNAVAILABLE,
            message=f"We can't check accounts at {bank_name or 'that bank'} automatically yet.",
        )
    try:
        body = _request(
            "POST", "misc/banks/resolve",
            {"bank": code, "account": number, "currency": "NGN"},
        )
    except urllib.error.HTTPError as exc:
        if 400 <= exc.code < 500 and exc.code not in (401, 403, 429):
            # Korapay answers 400 for an account the bank does not know.
            return Lookup(
                NOT_FOUND,
                message=f"We couldn't find that account at {bank_name}. Check the number.",
            )
        logger.warning("Korapay resolve failed (HTTP %s) for %s", exc.code, _tail(number))
        return Lookup(UNAVAILABLE, message="We couldn't check the account just now.")
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        logger.warning("Korapay resolve unreachable (%s) for %s", type(exc).__name__, _tail(number))
        return Lookup(UNAVAILABLE, message="We couldn't check the account just now.")

    data = body.get("data") or {}
    name = " ".join(str(data.get("account_name") or "").split()).upper()
    if body.get("status") and name:
        return Lookup(FOUND, account_name=name)
    return Lookup(
        NOT_FOUND,
        message=f"We couldn't find that account at {bank_name}. Check the number.",
    )
