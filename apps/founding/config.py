"""Join the Pioneers: every number and line of copy you might want to change.

Change a value here and redeploy; nothing else needs to move. Credentials
(email, Telegram, the alert mailbox) are not here: they come from environment
variables, read in ``config/settings/base.py``.

Values still in [brackets] in the brief are marked ``TODO(owner)``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

# --- Places --------------------------------------------------------------

#: How many founding schools this round takes.
TOTAL_PLACES = 10

#: How long a quote (and its slot-fee payment window) lasts.
QUOTE_VALIDITY = timedelta(days=7)


# --- Tiers ----------------------------------------------------------------
# Fees collected per term = number of students x average term fee.
#
# How the edges fall, reading the brief's ranges literally ("under", "to" is
# inclusive, "over"):
#   tier 1: below ₦10,000,000
#   tier 2: ₦10,000,000 up to and including ₦30,000,000
#   tier 3: above ₦30,000,000 up to and including ₦80,000,000
#   tier 4: above ₦80,000,000 up to and including ₦200,000,000
#   tier 5: above ₦200,000,000


@dataclass(frozen=True)
class Tier:
    number: int
    #: How the pricing page words the range.
    label: str
    #: Naira a term.
    price: int
    #: Naira, paid once to reserve a place, then credited against the first term.
    slot_fee: int


TIERS: tuple[Tier, ...] = (
    Tier(1, "Under ₦10M in fees a term", 30_000, 10_000),
    Tier(2, "₦10M to ₦30M", 60_000, 20_000),
    Tier(3, "₦30M to ₦80M", 120_000, 40_000),
    Tier(4, "₦80M to ₦200M", 250_000, 75_000),
    Tier(5, "Over ₦200M", 500_000, 150_000),
)

#: The tier boundaries in naira, matching the comment above.
TIER_1_BELOW = 10_000_000
TIER_2_UP_TO = 30_000_000
TIER_3_UP_TO = 80_000_000
TIER_4_UP_TO = 200_000_000


# --- Terms and perks -----------------------------------------------------

#: Shown wherever the price is.
NO_VACATION_CHARGE_LINE = "There is no charge for the long August and September vacation."

#: What setup costs a school that is not a founding school, in naira.
#: TODO(owner): the brief says ₦[SETUP VALUE]. While this is None the pages say
#: "Setup: free for Pioneers" and leave out the "worth ₦..." figure.
SETUP_FEE = None

#: Founding schools keep their price this long...
PRICE_HOLD_MONTHS = 12
#: ...and after that it rises by no more than this a year.
#: TODO(owner): the brief has [15]; confirm.
PRICE_INCREASE_CAP_PERCENT = 15

REFUND_LINE = "If we can't onboard your school, your slot fee is returned in full."

WHY_LIMITED_LINE = (
    "Places are limited because we set up each school personally: "
    "your classes, fees and students, done with you on a call."
)

FOUNDING_PERKS: tuple[str, ...] = (
    "Free setup, done for you",
    "A direct line to the founder",
    "One feature vote every term",
    f"Your price held for {PRICE_HOLD_MONTHS} months, then increases capped at "
    f"{PRICE_INCREASE_CAP_PERCENT}% a year",
    "Founding school status",
)


# --- Contact -------------------------------------------------------------

WHATSAPP_DISPLAY = "0813 551 3401"
WHATSAPP_URL = "https://wa.me/2348135513401"


# --- Bank details for slot fees ---------------------------------------
# TODO(owner): the brief has [BANK NAME / ACCOUNT NUMBER / ACCOUNT NAME].
# Left blank, each falls back to the BILLING_BANK_NAME, BILLING_ACCOUNT_NUMBER
# and BILLING_ACCOUNT_NAME environment variables the plan checkout already uses.
# If those are blank too, the thank-you page says the details will follow on
# WhatsApp instead of showing an empty account.
BANK_NAME = ""
ACCOUNT_NUMBER = ""
ACCOUNT_NAME = ""


# --- The form ------------------------------------------------------------

#: The terms a school can ask to start in. TODO(owner): update each round.
START_TERMS: tuple[tuple[str, str], ...] = (
    ("2026-27-t2", "Second term 2026/27 (January)"),
    ("2026-27-t3", "Third term 2026/27 (April)"),
    ("2027-28-t1", "First term 2027/28 (September)"),
)

#: Sensible ranges, so a typo can't produce a silly quote.
MIN_STUDENTS = 1
MAX_STUDENTS = 20_000
MIN_AVERAGE_FEE = 1_000
MAX_AVERAGE_FEE = 10_000_000


# --- Matching bank alerts to applications -------------------------------

#: A name score (0 to 1) at or above this is a clear match: the slot is marked paid.
CLEAR_NAME_SCORE = 0.85
#: At or above this, but below the clear score, is a near match: you get a
#: Telegram message to confirm or reject.
NEAR_NAME_SCORE = 0.60
#: A payment this long after the quote expired, with the right amount and a
#: clear name, is a near match rather than no match.
LATE_PAYMENT_GRACE = timedelta(days=3)
