"""What a school can use before it pays, and what a pass unlocks.

For the price page's first two cards. Both lists follow the setup lock, so keep
them in step with it when it changes:

* ``core.middleware.SchoolStatusMiddleware``: in setup, ``_CLOSED_IN_SETUP``
  (``students:student_create``, ``payments:record``) can't be opened, and
  ``_NOT_IN_SETUP`` (payments, messaging, parent_app, admissions) can be read
  but not changed. Every other screen works, results included.
* ``core.tenancy``: ``hide_parent_payments`` keeps parents from paying a school
  in setup.
* ``core.context_processors.LOCKED_URL_NAMES``: the buttons that open the pass
  pop-up.

Only features that are built are listed. Every tier gets every one of them.
"""

from __future__ import annotations

#: Works in setup, with no pass.
FREE_IN_SETUP: tuple[str, ...] = (
    "Import your students and fees",
    "Classes, terms and fee structures",
    "Student list and families",
    "Results and report cards",
    "Staff accounts",
)

#: Locked in setup; a pass opens them.
WITH_A_PASS: tuple[str, ...] = (
    "Record and confirm payments",
    "Receipts and reminders",
    "Add students one by one",
    "Parents pay the school",
    "Parent messages and admissions",
)

#: The one honest line above the tier cards.
SAME_FEATURES_LINE = "Every tier includes every feature. You pay by your school's size."
