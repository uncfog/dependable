"""Matching a credit alert to the application it pays for.

No reference codes. An alert pays an application when:

* the amount is exactly the slot fee quoted to that applicant;
* the sender name is a close fuzzy match to the name they said they'd pay from
  (or, if they left that blank, their own name or the school's);
* the payment was made inside the quote's validity window
  (from when they applied until the quote expires).

One clear match marks the slot paid and sends you a one-tap Telegram check
("Looks right" or "Not theirs", which undoes it). Anything less certain (a near name, more
than one clear candidate, or a clear name that paid a little late) sends you a
Telegram message with Confirm and Reject buttons. An alert is matched once:
it is stored under a fingerprint, and only an alert that is still new is matched.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import config
from .models import AlertStatus, BankAlert, GoLive, GoLiveStatus, PioneerApplication, Status

#: Words that say nothing about who paid.
_NOISE = {
    "MR", "MRS", "MS", "MISS", "DR", "CHIEF", "ALHAJI", "ALHAJA", "PASTOR", "REV", "PROF", "ENGR",
    "LTD", "LIMITED", "PLC", "NIG", "NIGERIA", "AND", "THE", "OF", "CO", "COMPANY",
}


def _tokens(name: str) -> list[str]:
    words = re.sub(r"[^A-Z ]+", " ", name.upper()).split()
    return [w for w in words if w not in _NOISE]


def _same_word(a: str, b: str) -> bool:
    """Equal, nearly equal, or one cut short (banks truncate long names)."""
    if a == b:
        return True
    if min(len(a), len(b)) >= 3 and (a.startswith(b) or b.startswith(a)):
        return True
    return SequenceMatcher(None, a, b).ratio() >= 0.85


def name_score(given: str, alert: str) -> float:
    """How alike two names are, from 0 to 1, ignoring order, titles and "Ltd"."""
    a, b = _tokens(given), _tokens(alert)
    if not a or not b:
        return 0.0
    whole = SequenceMatcher(None, " ".join(sorted(a)), " ".join(sorted(b))).ratio()
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    found = sum(1 for word in shorter if any(_same_word(word, other) for other in longer))
    coverage = found / len(shorter)
    if len(shorter) == 1:
        # One word alone ("ADA") is never enough for a clear match.
        coverage = min(coverage, (config.CLEAR_NAME_SCORE + config.NEAR_NAME_SCORE) / 2)
    return round(max(whole, coverage), 3)


def _in_window(application: PioneerApplication, when: datetime, has_time: bool, grace=None) -> bool:
    start, end = application.created_at, application.quote_valid_until
    if end is None:
        return False
    if grace:
        end = end + grace
    if has_time:
        return start <= when <= end
    local = timezone.localtime
    return local(start).date() <= when.date() <= local(end).date()


@dataclass(frozen=True)
class Candidate:
    """Something an alert could pay for: a Pioneer application's slot fee, or a
    Start setup school's go-live payment (``go_live`` set, ``application`` None)."""

    application: PioneerApplication | None
    score: float
    late: bool
    go_live: GoLive | None = None

    @property
    def name(self) -> str:
        return self.go_live.school.name if self.go_live else self.application.school_name


def _go_live_window(go_live: GoLive, when: datetime, has_time: bool, grace=None) -> bool:
    start, end = go_live.priced_at, go_live.price_valid_until
    if start is None or end is None:
        return False
    if grace:
        end = end + grace
    if has_time:
        return start <= when <= end
    local = timezone.localtime
    return local(start).date() <= when.date() <= local(end).date()


def go_live_candidates(alert: BankAlert) -> list[Candidate]:
    """Start setup schools this alert could be the go-live payment for."""
    if alert.amount is None or alert.occurred_at is None:
        return []
    found = []
    # The amount is the pass the owner picked, or the slot fee if they picked none.
    due = Q(amount_due=alert.amount) | Q(amount_due__isnull=True, slot_fee=alert.amount)
    for go_live in GoLive.objects.select_related("school").filter(
        due, status__in=(GoLiveStatus.SETUP, GoLiveStatus.LAPSED),
    ):
        score = max((name_score(n, alert.sender_name) for n in go_live.payer_names), default=0.0)
        if score < config.NEAR_NAME_SCORE:
            continue
        if _go_live_window(go_live, alert.occurred_at, alert.has_time):
            found.append(Candidate(None, score, late=False, go_live=go_live))
        elif _go_live_window(go_live, alert.occurred_at, alert.has_time, grace=config.LATE_PAYMENT_GRACE):
            found.append(Candidate(None, score, late=True, go_live=go_live))
    return found


def candidates(alert: BankAlert) -> list[Candidate]:
    """Applications this alert could pay for, best first."""
    if alert.amount is None or alert.occurred_at is None:
        return []
    found = []
    for application in PioneerApplication.objects.filter(
        status__in=(Status.QUOTED, Status.EXPIRED), slot_fee=alert.amount,
    ):
        score = max((name_score(n, alert.sender_name) for n in application.payer_names), default=0.0)
        if score < config.NEAR_NAME_SCORE:
            continue
        if _in_window(application, alert.occurred_at, alert.has_time):
            found.append(Candidate(application, score, late=False))
        elif _in_window(application, alert.occurred_at, alert.has_time, grace=config.LATE_PAYMENT_GRACE):
            found.append(Candidate(application, score, late=True))
    found += go_live_candidates(alert)
    return sorted(found, key=lambda c: (c.late, -c.score))


def mark_slot_paid(application: PioneerApplication, note: str, alert: BankAlert | None = None) -> bool:
    """Paying takes a place. Returns False if none was left: the application then
    goes to the waiting list, marked for a full refund."""
    from .models import PioneerSettings
    from .places import places_left

    PioneerSettings.objects.select_for_update().filter(pk=1).first()  # one place-taker at a time
    full = places_left() <= 0
    application.slot_paid_at = timezone.now()
    if full:
        application.status = Status.WAITING
        application.add_note(f"{note} No Founding School Cohort place left: refund due in full.")
    else:
        application.status = Status.SLOT_PAID
        application.add_note(note)
    application.save(update_fields=["status", "slot_paid_at", "admin_note"])
    if alert is not None:
        alert.application = application
        alert.save(update_fields=["application"])
    return not full


def match_alert(alert: BankAlert) -> str:
    """Match one new alert. Returns the alert's new status."""
    from .notify import send_near_match, send_slot_paid

    with transaction.atomic():
        alert = BankAlert.objects.select_for_update().get(pk=alert.pk)
        if alert.status != AlertStatus.NEW:
            return alert.status
        found = candidates(alert)
        alert.best_score = found[0].score if found else None
        clear = [c for c in found if c.score >= config.CLEAR_NAME_SCORE and not c.late]
        if len(clear) == 1 and len([c for c in found if not c.late]) == 1:
            alert.status = AlertStatus.MATCHED
            alert.save(update_fields=["status", "best_score"])
            if clear[0].go_live is not None:
                from .golive import make_live

                make_live(
                    clear[0].go_live.pk,
                    f"Paid: bank alert #{alert.pk}, {alert.sender_name}, matched automatically.", alert,
                )
                return alert.status
            application = clear[0].application
            had_place = mark_slot_paid(
                application, f"Slot paid: bank alert #{alert.pk}, {alert.sender_name}, matched automatically.", alert,
            )
            transaction.on_commit(lambda: send_slot_paid(application, alert, full=not had_place))
            return alert.status
        if found:
            alert.status = AlertStatus.NEAR
            alert.save(update_fields=["status", "best_score"])
            near = found[:3]
            transaction.on_commit(lambda: [send_near_match(alert, c) for c in near])
            return alert.status
        alert.status = AlertStatus.UNMATCHED
        alert.save(update_fields=["status", "best_score"])
        return alert.status


def record_alert(text: str, fallback_time: datetime | None = None) -> tuple[BankAlert, bool]:
    """Store an alert (once) and match it. Returns the alert and whether it was new."""
    from .alerts import fingerprint, parse_alert

    parsed = parse_alert(text, fallback_time)
    key = fingerprint(parsed, text)
    alert, created = BankAlert.objects.get_or_create(
        fingerprint=key,
        defaults={
            "raw_text": text[:20_000],
            "amount": parsed.amount if parsed else None,
            "sender_name": parsed.sender_name if parsed else "",
            "occurred_at": parsed.occurred_at if parsed else None,
            "has_time": parsed.has_time if parsed else True,
            "status": AlertStatus.NEW if parsed else AlertStatus.UNREADABLE,
        },
    )
    if created and parsed:
        match_alert(alert)
        alert.refresh_from_db()
    return alert, created


def resolve_near_match(alert_id: int, application_id: int, confirm: bool) -> str:
    """Your answer to a near match, from Telegram. Returns a line to show you."""
    with transaction.atomic():
        alert = BankAlert.objects.select_for_update().filter(pk=alert_id).first()
        application = PioneerApplication.objects.select_for_update().filter(pk=application_id).first()
        if alert is None or application is None:
            return "That alert or application no longer exists."
        if alert.status != AlertStatus.NEAR:
            return f"Already handled: {alert.get_status_display()}."
        if not confirm:
            alert.status = AlertStatus.REJECTED
            alert.save(update_fields=["status"])
            return f"Rejected: {alert.sender_name} is not {application.school_name}."
        if application.status not in (Status.QUOTED, Status.EXPIRED):
            return f"{application.school_name} is already {application.get_status_display().lower()}."
        alert.status = AlertStatus.CONFIRMED
        alert.save(update_fields=["status"])
        if not mark_slot_paid(
            application, f"Slot paid: bank alert #{alert.pk}, {alert.sender_name}, confirmed on Telegram.", alert,
        ):
            return f"Confirmed, but no place is left: {application.school_name} is on the waiting list. Refund due."
        return f"Confirmed: {application.school_name} has paid its slot fee."


def resolve_auto_match(alert_id: int, application_id: int, confirm: bool) -> str:
    """Your one tap on an automatic match: confirm it, or undo it."""
    with transaction.atomic():
        alert = BankAlert.objects.select_for_update().filter(pk=alert_id).first()
        application = PioneerApplication.objects.select_for_update().filter(pk=application_id).first()
        if alert is None or application is None:
            return "That alert or application no longer exists."
        if alert.status != AlertStatus.MATCHED or alert.application_id != application.pk:
            return f"Already handled: {alert.get_status_display()}."
        if confirm:
            alert.status = AlertStatus.CONFIRMED
            alert.save(update_fields=["status"])
            return f"Confirmed: {application.school_name} has paid its slot fee."
        if application.status != Status.SLOT_PAID:
            return f"Can't undo: {application.school_name} is already {application.get_status_display().lower()}."
        alert.status = AlertStatus.REJECTED
        alert.application = None
        alert.save(update_fields=["status", "application"])
        application.status = Status.QUOTED
        application.slot_paid_at = None
        application.add_note(f"Slot payment from bank alert #{alert.pk} undone on Telegram: not theirs.")
        application.save(update_fields=["status", "slot_paid_at", "admin_note"])
        return f"Undone: {application.school_name} is back to quoted."


def resolve_go_live_near(alert_id: int, go_live_id: int, confirm: bool) -> str:
    """Your answer to a near match for a Start setup school."""
    from .golive import make_live

    with transaction.atomic():
        alert = BankAlert.objects.select_for_update().filter(pk=alert_id).first()
        go_live = GoLive.objects.select_related("school").filter(pk=go_live_id).first()
        if alert is None or go_live is None:
            return "That alert or school no longer exists."
        if alert.status != AlertStatus.NEAR:
            return f"Already handled: {alert.get_status_display()}."
        if not confirm:
            alert.status = AlertStatus.REJECTED
            alert.save(update_fields=["status"])
            return f"Rejected: {alert.sender_name} is not {go_live.school.name}."
        if go_live.status not in (GoLiveStatus.SETUP, GoLiveStatus.LAPSED):
            return f"{go_live.school.name} is already {go_live.get_status_display().lower()}."
        alert.status = AlertStatus.CONFIRMED
        alert.save(update_fields=["status"])
        done = make_live(go_live.pk, f"Paid: bank alert #{alert.pk}, {alert.sender_name}, confirmed on Telegram.", alert)
    if done.status == GoLiveStatus.LIVE:
        return f"Confirmed: {go_live.school.name} is live."
    return f"Confirmed, but no place is left: {go_live.school.name} stays in setup. Refund due."


def resolve_go_live_auto(alert_id: int, go_live_id: int, confirm: bool) -> str:
    """Your one tap on an automatic go-live: confirm it, or undo it."""
    from .golive import undo_live

    with transaction.atomic():
        alert = BankAlert.objects.select_for_update().filter(pk=alert_id).first()
        go_live = GoLive.objects.select_related("school").filter(pk=go_live_id).first()
        if alert is None or go_live is None:
            return "That alert or school no longer exists."
        if alert.status != AlertStatus.MATCHED or alert.go_live_id != go_live.pk:
            return f"Already handled: {alert.get_status_display()}."
        if confirm:
            alert.status = AlertStatus.CONFIRMED
            alert.save(update_fields=["status"])
            return f"Confirmed: {go_live.school.name} paid to go live."
        alert.status = AlertStatus.REJECTED
        alert.go_live = None
        alert.save(update_fields=["status", "go_live"])
        undo_live(go_live.pk, f"Go-live payment from bank alert #{alert.pk} undone on Telegram: not theirs.")
        return f"Undone: {go_live.school.name} is back in setup."
