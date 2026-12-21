"""Join the Founding School Cohort: the copy and limits that are not prices.

Prices, slot fees, the number of places, how long a quote lasts, the price hold,
bank details, the WhatsApp number and the Telegram chat are edited in the admin
(Pricing tiers and Pioneer settings), so changing them needs no deploy. The
defaults below only seed those rows the first time. Credentials (email,
Telegram token, the alert mailbox) come from environment variables, read in
``config/settings/base.py``.
"""

from __future__ import annotations

from datetime import timedelta

# --- Seed values for the admin-editable rows ------------------------------
# (number, label, fees per term from, price per term, slot fee), naira.
# Edges, reading the brief literally ("under", "to" inclusive, "over"):
#   tier 1: below ₦10,000,000
#   tier 2: ₦10,000,000 up to and including ₦30,000,000
#   tier 3: above ₦30,000,000 up to and including ₦80,000,000
#   tier 4: above ₦80,000,000 up to and including ₦200,000,000
#   tier 5: above ₦200,000,000
DEFAULT_TIERS: tuple[tuple[int, str, int, int, int], ...] = (
    (1, "Under ₦10M", 0, 45_000, 10_000),
    (2, "₦10M to ₦30M", 10_000_000, 60_000, 20_000),
    (3, "₦30M to ₦80M", 30_000_001, 120_000, 40_000),
    (4, "₦80M to ₦200M", 80_000_001, 250_000, 75_000),
    (5, "Over ₦200M", 200_000_001, 500_000, 150_000),
)
DEFAULT_WHATSAPP_NUMBER = "2348135513401"


# --- Copy ------------------------------------------------------------------

NO_VACATION_CHARGE_LINE = "There is no charge for the long August and September vacation."

#: What setup costs a school that is not a founding school, in naira.
#: TODO(owner): the brief says ₦[SETUP VALUE]. While this is None the pages say
#: "Setup: free for the Founding School Cohort" and leave out the "worth ₦..." figure.
SETUP_FEE = None

REFUND_LINE = "If we can't onboard your school, your slot fee is returned in full."
#: The Go live screen's line, now that going live is paying for a pass.
PASS_REFUND_LINE = "Can't onboard you? Full refund."

WHY_LIMITED_LINE = (
    "Places are limited because we set up each school personally: "
    "your classes, fees and students, done with you on a call."
)

#: Sent with the WhatsApp button. No names or amounts: nothing personal goes in a URL.
WHATSAPP_PROOF_TEXT = "Hello SchoolCord, I'm sending proof of my Founding School Cohort slot fee payment."


# --- The form ----------------------------------------------------------------

#: Sensible ranges, so a typo can't produce a silly quote.
MIN_STUDENTS = 1
MAX_STUDENTS = 20_000
MIN_AVERAGE_FEE = 1_000
MAX_AVERAGE_FEE = 10_000_000
MIN_TERMS = 1
MAX_TERMS = 4


# --- Matching bank alerts to applications -----------------------------------

#: A name score (0 to 1) at or above this is a clear match: the slot is marked paid.
CLEAR_NAME_SCORE = 0.85
#: At or above this, but below the clear score, is a near match: you get a
#: Telegram message to confirm or reject.
NEAR_NAME_SCORE = 0.60
#: A payment this long after the quote expired, with the right amount and a
#: clear name, is a near match rather than no match.
LATE_PAYMENT_GRACE = timedelta(days=3)
