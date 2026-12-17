"""Reading credit alerts: amount, sender name and time.

Minimal on purpose. Nigerian banks word their alerts differently, so this looks
for the common labels ("Amount", "Amt", "Credit Amount", "Description",
"Narration", "Sender", "Value Date", "Time of Transaction"), and for the
app-style "You received ₦20,000.00 from ADA OBI". It refuses anything that reads
as a debit. When it can't read an alert, the alert is kept as unreadable for you
to look at in the admin, and nothing is matched.

Times in alerts are Nigerian time (WAT).
"""

from __future__ import annotations

import email
import email.policy
import hashlib
import html
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

LAGOS = ZoneInfo("Africa/Lagos")

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}

_MONEY = r"(?:NGN|N|₦|&#8358;)?\s*([0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]{1,2})?|[0-9]+(?:\.[0-9]{1,2})?)"

_AMOUNT_PATTERNS = (
    re.compile(r"(?:credit\s+amount|amount\s+credited|amount|amt)\s*[:=\-]?\s*" + _MONEY, re.I),
    re.compile(r"received\s+" + _MONEY, re.I),
    re.compile(r"(?:NGN|₦)\s*([0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]{1,2})?|[0-9]+(?:\.[0-9]{1,2})?)", re.I),
)

_NAME = r"([A-Za-z][A-Za-z .'&\-]{1,80}?)"
_NAME_END = r"(?=\s*(?:/|\||,|;|\bto\b|\bref\b|\bvia\b|\bon\b|\bfor\b|\bnarration\b|\bamount\b|\d|\n|$))"

_SENDER_PATTERNS = (
    re.compile(r"(?:sender(?:'s)?(?:\s+name)?|originator(?:\s+name)?|from\s+account\s+name|payer)\s*[:=\-]\s*" + _NAME + _NAME_END, re.I),
    re.compile(r"\bfrom[\s/:\-]+" + _NAME + _NAME_END, re.I),
)

_DATE = re.compile(
    r"\b(\d{1,2})[-/ ]([A-Za-z]{3,9}|\d{1,2})[-/ ,]+(\d{4}|\d{2})\b"
    r"|\b(\d{4})-(\d{2})-(\d{2})\b",
)
_TIME = re.compile(r"\b(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AaPp][Mm])?\b")

#: A forwarded email's own header block ("From:", "Date:", ...), up to the first
#: blank line. Its sender and date are the forwarder's, not the payment's.
_FORWARD_BLOCK = re.compile(
    r"^[ >-]*(?:-+\s*forwarded message\s*-+|-+\s*original message\s*-+|begin forwarded message:)[^\n]*\n"
    r"(?:[ >]*[A-Za-z-]+\s*:[^\n]*\n)*",
    re.I | re.M,
)
#: Any other header line naming an address.
_FORWARD_HEADER = re.compile(r"^\s*(?:>\s*)?(?:from|to|cc|subject|sent|reply-to)\s*:.*(?:@|<)", re.I | re.M)
_DATE_LABEL = re.compile(r"(?:value\s+date|transaction\s+date|txn\s+date|date)\s*[:=\-]?\s*", re.I)
_TIME_LABEL = re.compile(r"time(?:\s+of\s+transaction)?\s*[:=\-]?\s*", re.I)
_DEBIT = re.compile(r"\bdebit(?:ed)?\b", re.I)
_CREDIT = re.compile(r"\bcredit(?:ed)?\b|\breceived\b|\bdeposit\b", re.I)


@dataclass(frozen=True)
class ParsedAlert:
    amount: Decimal
    sender_name: str
    occurred_at: datetime
    has_time: bool


def clean_text(text: str) -> str:
    """Plain text from an alert body, which is often HTML."""
    text = _FORWARD_BLOCK.sub("", text)
    text = _FORWARD_HEADER.sub("", text)
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>|</(?:p|div|tr|li|h\d)>", "\n", text)
    text = re.sub(r"(?i)</t[dh]>", " | ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text).replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def _amount(text: str) -> Decimal | None:
    for pattern in _AMOUNT_PATTERNS:
        for match in pattern.finditer(text):
            try:
                value = Decimal(match.group(1).replace(",", ""))
            except InvalidOperation:
                continue
            if value > 0:
                return value
    return None


def _sender(text: str) -> str:
    for pattern in _SENDER_PATTERNS:
        for match in pattern.finditer(text):
            name = re.sub(r"\s+", " ", match.group(1)).strip(" .-'&")
            # "from your account", "from 0123..." and bank boilerplate aren't names.
            if len(name) >= 3 and name.lower().split()[0] not in {"your", "our", "the", "account", "a"}:
                return name.upper()
    return ""


def _labelled(label: re.Pattern, value: re.Pattern, text: str):
    """``value`` straight after ``label``, else None."""
    for found in label.finditer(text):
        match = value.match(text, found.end())
        if match:
            return match
    return None


def _when(text: str, fallback: datetime | None) -> tuple[datetime | None, bool]:
    date_match = _labelled(_DATE_LABEL, _DATE, text) or _DATE.search(text)
    if date_match:
        try:
            if date_match.group(4):
                year, month, day = int(date_match.group(4)), int(date_match.group(5)), int(date_match.group(6))
            else:
                day, month_s, year_s = date_match.group(1), date_match.group(2), date_match.group(3)
                month = int(month_s) if month_s.isdigit() else _MONTHS[month_s[:3].lower()]
                day = int(day)
                year = int(year_s) + (2000 if len(year_s) == 2 else 0)
            # A labelled time, else one just after the date ("17/12/2026 at 09:15").
            time_match = _labelled(_TIME_LABEL, _TIME, text) or _TIME.search(
                text, date_match.end(), date_match.end() + 12,
            )
            hour = minute = second = 0
            has_time = False
            if time_match:
                hour, minute = int(time_match.group(1)), int(time_match.group(2))
                second = int(time_match.group(3) or 0)
                meridiem = (time_match.group(4) or "").lower()
                if meridiem == "pm" and hour < 12:
                    hour += 12
                elif meridiem == "am" and hour == 12:
                    hour = 0
                has_time = hour < 24 and minute < 60
                if not has_time:
                    hour = minute = second = 0
            return datetime(year, month, day, hour, minute, second, tzinfo=LAGOS), has_time
        except (KeyError, ValueError):
            pass
    if fallback is not None:
        return fallback, True
    return None, False


def parse_alert(text: str, fallback_time: datetime | None = None) -> ParsedAlert | None:
    """The amount, sender and time in a credit alert, or None if it can't tell."""
    text = clean_text(text)
    if _DEBIT.search(text) and not _CREDIT.search(text):
        return None
    amount, sender = _amount(text), _sender(text)
    occurred_at, has_time = _when(text, fallback_time)
    if amount is None or not sender or occurred_at is None:
        return None
    return ParsedAlert(amount=amount, sender_name=sender, occurred_at=occurred_at, has_time=has_time)


def body_of(raw: bytes) -> tuple[str, datetime | None]:
    """The text of an email (subject included) and its Date header."""
    message = email.message_from_bytes(raw, policy=email.policy.default)
    parts = []
    preferred = message.get_body(preferencelist=("plain", "html"))
    for part in [preferred] if preferred else message.walk():
        if part is not None and part.get_content_maintype() == "text":
            try:
                parts.append(part.get_content())
            except (LookupError, ValueError):
                continue
    sent = None
    if message["Date"]:
        try:
            sent = parsedate_to_datetime(str(message["Date"]))
        except (TypeError, ValueError):
            sent = None
    subject = str(message["Subject"] or "")
    return subject + "\n" + "\n".join(parts), sent


def fingerprint(parsed: ParsedAlert | None, text: str) -> str:
    """The same payment gives the same fingerprint, however many times it's forwarded."""
    if parsed is not None:
        key = f"{parsed.amount:.2f}|{parsed.sender_name}|{parsed.occurred_at.isoformat()}"
    else:
        key = "raw|" + re.sub(r"\s+", " ", clean_text(text)).strip().lower()
    return hashlib.sha256(key.encode()).hexdigest()
