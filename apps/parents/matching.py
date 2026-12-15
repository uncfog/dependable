"""How a parent's transfer is tied to a child. The one place that decides it.

Today SchoolCord never holds money: the parent transfers to the school's own
account and types a reference in the narration, and the bursar matches the
transfer by eye in Pending receipts. The reference is:

* the child's pay code, for one child (``CD-4F7K2XQ``), or
* the payment's own reference, for a family paying in one transfer (``PP-…``).

The views ask only :func:`narration_for` (what to tell the parent to type) and
:func:`match_narration` (what a narration from a bank line points at). To move to
virtual accounts (Kora Pay, Paystack, Flutterwave), replace these two functions:
``narration_for`` would return the virtual account to pay into, and a provider
webhook would call ``match_narration`` with the account it credited. No view
needs to change.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .models import CODE_PREFIX, ParentPayment, PayCode

#: A family payment's reference, as ``services.new_reference`` makes it.
REFERENCE_PREFIX = "PP-"


@dataclass(frozen=True)
class Narration:
    """What the parent types in the transfer's narration, and why."""

    text: str
    #: "pay_code" for one child, "reference" for several in one transfer.
    kind: str


def narration_for(students, *, family_reference: str = "") -> Narration:
    """What the parent puts in the narration for a transfer covering ``students``."""
    from . import services

    students = list(students)
    if len(students) == 1:
        return Narration(text=services.pay_code_for(students[0]), kind="pay_code")
    return Narration(text=family_reference or services.new_reference(), kind="reference")


@dataclass(frozen=True)
class Match:
    """What a narration points at. Exactly one of the two is set."""

    pay_code: PayCode | None = None
    report: ParentPayment | None = None


def match_narration(school, narration: str) -> Match | None:
    """The child (by pay code) or family payment (by reference) a bank narration
    names, at ``school``. ``None`` when it names nothing there.

    Banks mangle narrations: words run together, dashes vanish, case changes. So
    the whole narration is squeezed to letters and digits and each code is looked
    for inside it.
    """
    from . import services

    squeezed = re.sub(r"[^A-Za-z0-9]", "", narration or "").upper()
    if not squeezed:
        return None
    ref_letters = REFERENCE_PREFIX.rstrip("-")
    for start in [m.start() for m in re.finditer(ref_letters, squeezed)]:
        reference = f"{REFERENCE_PREFIX}{squeezed[start + len(ref_letters):start + len(ref_letters) + 6]}"
        report = ParentPayment.objects.filter(reference=reference, school=school).first()
        if report is not None:
            return Match(report=report)
    code_letters = CODE_PREFIX.rstrip("-")
    for start in [m.start() for m in re.finditer(code_letters, squeezed)]:
        for length in (len(code_letters) + 7, len(code_letters) + 5):
            code = services.normalise_code(squeezed[start:start + length])
            if not code:
                continue
            row = (PayCode.objects.select_related("student")
                   .filter(code=code, student__school=school).first())
            if row is not None:
                return Match(pay_code=row)
    return None
