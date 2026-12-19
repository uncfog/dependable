"""Checks on the email address and phone number a person gives for their own account.

Used where someone signs up, is invited, or changes their email: the places a
made-up or throwaway contact would let an account in that nobody can reach.

Email, in order:

1. **Written like an email**: Django's own validator.
2. **Not a misspelt common provider**: ``ada@gmial.com`` is refused with
   "did you mean ada@gmail.com?", because the person meant Gmail and would never
   get our emails.
3. **Not a disposable address**: the domains in ``data/disposable_email_domains.txt``,
   the public list kept at github.com/disposable-email-domains (CC0), and any
   subdomain of them. Refresh it by downloading ``disposable_email_blocklist.conf``
   from that project over the file.
4. **A domain that takes email**: a DNS lookup for its mail servers (or, failing
   that, an address). A domain that does not exist is refused. A lookup that times
   out or errors lets the address through: a slow DNS server must never stop a real
   school signing up. Switched on by ``EMAIL_DNS_CHECK`` (on in production, off in
   development and tests, which use made-up ``.test`` domains).

Phone: a Nigerian mobile number (070, 080, 081, 090, 091), and not an obvious
filler such as 0800 000 0000 or 0801 234 5678. See :func:`check_phone`.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

log = logging.getLogger(__name__)

_LIST = Path(__file__).resolve().parent / "data" / "disposable_email_domains.txt"

#: Misspellings of the providers Nigerian schools use, and what was meant.
TYPOS = {
    "gmial.com": "gmail.com", "gmai.com": "gmail.com", "gamil.com": "gmail.com",
    "gnail.com": "gmail.com", "gmaill.com": "gmail.com", "gmail.co": "gmail.com",
    "gmail.con": "gmail.com", "gmail.cm": "gmail.com", "gmail.om": "gmail.com",
    "gmal.com": "gmail.com", "gmil.com": "gmail.com", "gmail.comm": "gmail.com",
    "yaho.com": "yahoo.com", "yahooo.com": "yahoo.com", "yahoo.con": "yahoo.com",
    "yahoo.cm": "yahoo.com", "yhoo.com": "yahoo.com", "yahoo.co": "yahoo.com",
    "hotmial.com": "hotmail.com", "hotmail.con": "hotmail.com", "hotmai.com": "hotmail.com",
    "outlok.com": "outlook.com", "outlook.con": "outlook.com", "outllok.com": "outlook.com",
    "icloud.con": "icloud.com", "iclod.com": "icloud.com",
}

#: Subscriber numbers nobody really has.
_FILLER = {"12345678", "23456789", "87654321", "98765432"}


@lru_cache(maxsize=1)
def disposable_domains() -> frozenset[str]:
    with _LIST.open(encoding="utf-8") as handle:
        return frozenset(
            line.strip().lower() for line in handle
            if line.strip() and not line.startswith("#")
        )


def is_disposable(domain: str) -> bool:
    """``domain`` or any domain it sits under is on the list."""
    parts = domain.lower().strip(".").split(".")
    listed = disposable_domains()
    return any(".".join(parts[i:]) in listed for i in range(len(parts) - 1))


@lru_cache(maxsize=512)
def takes_email(domain: str) -> bool:
    """Whether ``domain`` exists and can receive email. ``True`` when unsure."""
    try:
        import dns.exception
        import dns.resolver
    except ImportError:  # pragma: no cover - installed with requirements.txt
        return True
    resolver = dns.resolver.Resolver()
    resolver.lifetime = 3.0
    try:
        answer = resolver.resolve(domain, "MX")
        # A "null MX" (RFC 7505) says the domain takes no email at all.
        return not all(str(r.exchange) == "." for r in answer)
    except dns.resolver.NXDOMAIN:
        return False
    except dns.resolver.NoAnswer:
        pass  # no MX: mail goes to the domain's own address, if it has one
    except dns.exception.DNSException as exc:
        log.info("Email domain lookup for %s did not finish: %s", domain, exc)
        return True
    for kind in ("A", "AAAA"):
        try:
            resolver.resolve(domain, kind)
            return True
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
            continue
        except dns.exception.DNSException:
            return True
    return False


def check_email(value: str) -> str:
    """The address, trimmed, if it is one a person can really be reached at."""
    email = (value or "").strip()
    validate_email(email)
    local, _, domain = email.rpartition("@")
    domain = domain.lower()
    if domain in TYPOS:
        raise ValidationError(
            f"Check the spelling. Did you mean {local}@{TYPOS[domain]}?", code="email_typo",
        )
    if is_disposable(domain):
        raise ValidationError(
            "Use an email address you'll keep. Temporary (disposable) email addresses "
            "can't be used.",
            code="email_disposable",
        )
    if getattr(settings, "EMAIL_DNS_CHECK", False) and not takes_email(domain):
        raise ValidationError(
            f"{domain} doesn't take email. Check the spelling of your email address.",
            code="email_domain",
        )
    return f"{local}@{domain}"


def check_phone(value: str) -> str:
    """A Nigerian mobile number in the form ``08031234567``, or a ValidationError."""
    from apps.students.validators import normalise_phone, validate_phone

    phone = normalise_phone(value or "")
    if not phone:
        raise ValidationError("Enter a phone number we can reach you on.", code="required")
    validate_phone(phone)
    subscriber = phone[3:]
    if len(set(subscriber)) == 1 or subscriber in _FILLER:
        raise ValidationError(
            "That doesn't look like a real number. Enter the mobile number you use.",
            code="phone_filler",
        )
    return phone
