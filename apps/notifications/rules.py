"""Activity notifications, read off the audit log.

Every change to money and access is already written as an ``AuditEvent`` (see
apps/audit/recording.py), from the web, the admin or a command. Hanging the
notifications off that one record means a new screen that records a payment
notifies people without anyone remembering to wire it in.

A recorded payment writes two events: its ``PaymentTransaction`` and its
``Payment``. One-child payments are told from the ``Payment`` (it names the
child); shared family payments from the transaction (it is one sum, however
many children it covers). Each payment is told about once.

What is told straight away (the 16 Dec review): money waiting to be checked
(including parents' reports), voids, changes to where parents pay and its
verification, new staff, and the school's own status. A payment recorded or
checked as confirmed is not: it goes into each person's daily summary
(reminders.daily_summary, about 6pm Lagos), so a busy day is one notice, not
fifty.

Who is told: everyone who works at that campus (and the owners, who look after
every campus), except the person who did it. They already have the success message
on their own screen. Things about one person's account (a role change, two-step
sign-in, ownership) stay with that person and the owners.

A failure here must never undo the payment that caused it, so :func:`handle`
runs each rule in its own savepoint and swallows its errors.
"""

from __future__ import annotations

import logging
from decimal import Decimal

from django.urls import reverse

from apps.core.roles import Role

from .delivery import campus_everyone, campus_staff_all, notify, owners
from .models import Kind

log = logging.getLogger(__name__)


def naira(amount) -> str:
    amount = Decimal(amount or 0)
    if amount == amount.to_integral_value():
        return f"₦{amount:,.0f}"
    return f"₦{amount:,.2f}"


def _who(event) -> str:
    if event.actor is not None:
        return event.actor.get_full_name() or event.actor.get_username()
    return event.actor_name or "SchoolCord"


def _payment(event):
    from apps.payments.models import Payment, TransactionKind

    payment = (
        Payment.all_objects.select_related("student", "transaction", "recorded_by")
        .filter(pk=event.target_id).first()
    )
    if payment is None:
        return None
    if payment.transaction_id and payment.transaction.kind == TransactionKind.FAMILY:
        return None  # told once, from the shared transaction
    return payment


def _transaction(event):
    from apps.payments.models import PaymentTransaction, TransactionKind

    txn = (
        PaymentTransaction.all_objects.select_related("family", "recorded_by")
        .filter(pk=event.target_id).first()
    )
    if txn is None or txn.kind != TransactionKind.FAMILY:
        return None  # a one-child transaction is told from its payment
    return txn


def _payment_created(event):
    from apps.payments.models import PaymentStatus

    payment = _payment(event)
    if payment is None:
        return
    url = reverse("payments:payment_detail", args=[payment.pk])
    what = f"{naira(payment.amount)} for {payment.student.full_name}"
    if payment.status == PaymentStatus.PENDING:
        from apps.payments.models import PaymentSource

        body = f"Recorded by {_who(event)}. Check it against the bank before it counts."
        title = f"{what} is waiting to be checked"
        if payment.source == PaymentSource.PARENT:
            payer = (payment.transaction.payer_name if payment.transaction_id else "") or "A parent"
            # "[parent name] sent ₦X to [school]'s account for [child]", as the owner asked.
            title = (
                f"{payer} sent {naira(payment.amount)} to {payment.school.name}'s account "
                f"for {payment.student.full_name}"
            )[:160]
            body = (
                f"Find it in the school account (narration {payment.reference or 'not given'}) "
                "and confirm it. It counts once you do."
            )
            from apps.schools.models import SchoolStatus

            if payment.school.status == SchoolStatus.SETUP:
                # Locked until the school goes live: the amount, never who or for whom.
                title = f"Parent payment waiting · {naira(payment.amount)}"
                body = "Go live to see it."
                url = reverse("founding:go_live")
        notify(
            campus_everyone(payment.school_id, payment.branch_id),
            kind=Kind.PAYMENT_WAITING, title=title,
            body=body,
            url=url, school_id=payment.school_id, branch_id=payment.branch_id,
            event=event, exclude=event.actor,
        )
    # Confirmed straight away: told in the daily summary instead.


def _payment_status(event, *, voided: bool):
    payment = _payment(event)
    if payment is None:
        return
    if not voided:
        return  # a checked payment is in the daily summary
    what = f"{naira(payment.amount)} for {payment.student.full_name}"
    reason = (payment.void_reason or "").strip()
    title, kind = f"{what} was voided", Kind.PAYMENT_VOIDED
    body = f"Voided by {_who(event)}." + (f" Reason: {reason}" if reason else "")
    notify(
        campus_everyone(payment.school_id, payment.branch_id),
        kind=kind, title=title, body=body,
        url=reverse("payments:payment_detail", args=[payment.pk]),
        school_id=payment.school_id, branch_id=payment.branch_id,
        event=event, exclude=event.actor,
    )


def _shared_label(txn) -> str:
    payer = txn.payer_name or (txn.family.name if txn.family_id else "")
    return f"{naira(txn.amount)} shared payment" + (f" from {payer}" if payer else "")


def _transaction_created(event):
    from apps.payments.models import PaymentStatus

    txn = _transaction(event)
    if txn is None:
        return
    url = reverse("payments:shared_detail", args=[txn.pk])
    if txn.status == PaymentStatus.PENDING:
        notify(
            campus_everyone(txn.school_id, txn.branch_id),
            kind=Kind.PAYMENT_WAITING, title=f"{_shared_label(txn)} is waiting to be checked",
            body=f"Recorded by {_who(event)}. Check it against the bank before it counts.",
            url=url, school_id=txn.school_id, branch_id=txn.branch_id,
            event=event, exclude=event.actor,
        )
    # Confirmed straight away: told in the daily summary instead.


def _transaction_status(event, *, voided: bool):
    txn = _transaction(event)
    if txn is None:
        return
    if not voided:
        return  # a checked payment is in the daily summary
    reason = (txn.void_reason or "").strip()
    title, kind = f"{_shared_label(txn)} was voided", Kind.PAYMENT_VOIDED
    body = f"Voided by {_who(event)}." + (f" Reason: {reason}" if reason else "")
    notify(
        campus_everyone(txn.school_id, txn.branch_id),
        kind=kind, title=title, body=body,
        url=reverse("payments:shared_detail", args=[txn.pk]),
        school_id=txn.school_id, branch_id=txn.branch_id,
        event=event, exclude=event.actor,
    )


def _import(event, *, undone: bool):
    title = (f"An import was undone: {event.target_label}" if undone
             else f"Records imported from {event.target_label}")
    body = f"By {_who(event)}."
    if undone:
        reason = (event.changes.get("reason") or [None, ""])[1]
        if reason:
            body += f" Reason: {reason}"
    notify(
        campus_everyone(event.school_id, event.branch_id), kind=Kind.IMPORT,
        title=title, body=body,
        url=reverse("onboarding:detail", args=[event.target_id]),
        school_id=event.school_id, branch_id=event.branch_id, event=event, exclude=event.actor,
    )


def _role_label(value) -> str:
    try:
        return Role(value).label
    except ValueError:
        return str(value or "")


def _staff(event, *, created: bool):
    from django.contrib.auth import get_user_model

    person = get_user_model().objects.filter(pk=event.target_id).first()
    if person is None or person.school_id is None or person.role == Role.PLATFORM_OWNER:
        return
    name = person.get_full_name() or person.get_username()
    url = reverse("staff:list")
    if created:
        # The campus meets its new colleague; the new person is not told about themselves.
        notify(
            [p for p in campus_everyone(person.school_id, person.branch_id) if p.pk != person.pk],
            kind=Kind.STAFF,
            title=f"New staff account: {name}",
            body=f"{_role_label(person.role)}, added by {_who(event)}.",
            url=url, school_id=person.school_id, branch_id=person.branch_id,
            event=event, exclude=event.actor,
        )
        return
    changes = event.changes or {}
    if "role" in changes:
        new = _role_label(changes["role"][1])
        notify(owners(person.school_id), kind=Kind.STAFF,
               title=f"{name} is now {new}", body=f"Changed by {_who(event)}.",
               url=url, school_id=person.school_id, event=event, exclude=event.actor)
        notify([person], kind=Kind.STAFF, title=f"Your role is now {new}",
               body=f"Changed by {_who(event)}.", school_id=person.school_id,
               event=event, exclude=event.actor)
    if "is_active" in changes:
        on = bool(changes["is_active"][1])
        notify(owners(person.school_id), kind=Kind.STAFF,
               title=f"{name}'s account was {'switched back on' if on else 'switched off'}",
               body=f"By {_who(event)}.", url=url, school_id=person.school_id,
               event=event, exclude=event.actor)


def _security(event):
    from django.contrib.auth import get_user_model

    person = get_user_model().objects.filter(pk=event.target_id).first()
    if person is None or person.school_id is None:
        return
    name = person.get_full_name() or person.get_username()
    settings_url = reverse("accounts:settings")
    if event.action == "mfa.reset":
        notify([person], kind=Kind.SECURITY, title="Your two-step sign-in was reset",
               body=f"By {_who(event)}. Set it up again from Account settings.",
               url=settings_url, school_id=person.school_id, event=event,
               exclude=event.actor)
        notify(owners(person.school_id), kind=Kind.SECURITY,
               title=f"{name}'s two-step sign-in was reset", body=f"By {_who(event)}.",
               url=reverse("staff:list"), school_id=person.school_id, event=event,
               exclude=event.actor)
    elif event.action == "mfa.recovery_code_used":
        # The person is told even though they did it: if it was not them, they need to know.
        notify([person], kind=Kind.SECURITY, title="A recovery code was used to sign in",
               body="If this was not you, change your password and tell the school owner.",
               url=settings_url, school_id=person.school_id, event=event)
        notify(owners(person.school_id), kind=Kind.SECURITY,
               title=f"{name} signed in with a recovery code",
               url=reverse("staff:list"), school_id=person.school_id, event=event,
               exclude=person)


_OWNERSHIP_TITLES = {
    "ownership.transfer_started": "An ownership transfer was started",
    "ownership.transfer_cancelled": "An ownership transfer was cancelled",
    "ownership.transfer_declined": "An ownership transfer was declined",
    "ownership.transferred": "Ownership of the school was handed over",
}


def _ownership(event):
    notify(
        owners(event.school_id), kind=Kind.OWNERSHIP,
        title=_OWNERSHIP_TITLES[event.action], body=event.target_label,
        url=reverse("accounts:settings") + "#ownership",
        school_id=event.school_id, event=event, exclude=event.actor,
    )


def _bank_account(event):
    """Tell the owners and bursars when "where parents pay" is verified, or
    stops being: it decides whether parents can pay the school at all."""
    from apps.core.branding import PRODUCT_NAME
    from apps.schools.models import School

    changes = event.changes or {}
    school = School.all_objects.filter(pk=event.school_id).first()
    if school is None:
        return
    people = owners(school.pk) + campus_staff_all(school.pk, (Role.BURSAR,))
    url = reverse("core:payment_account")
    if "status" in changes:
        _school_status(event, school)
    details = [key for key in ("bank_name", "bank_account_number", "bank_account_name")
               if key in changes]
    if details:
        notify(people, kind=Kind.BANK_ACCOUNT,
               title="Where parents pay was changed",
               body=f"By {_who(event)}: now {school.bank_name or 'no bank'} "
                    f"{(school.bank_account_number or '')[-4:].rjust(10, '•')}. "
                    "If you did not expect this, check it at once.",
               url=url, school_id=school.pk, event=event, exclude=event.actor)
    change = changes.get("bank_verified_at")
    if not change:
        return
    before, after = change
    if after and not before:
        notify(people, kind=Kind.BANK_ACCOUNT,
               title="Your bank account is verified",
               body=f"Parents can now find {school.name} and pay fees through {PRODUCT_NAME}, "
                    f"into {school.bank_name} {school.bank_account_number[-4:].rjust(10, '•')}.",
               url=url, school_id=school.pk, event=event, exclude=event.actor)
    elif before and not after:
        notify(people, kind=Kind.BANK_ACCOUNT,
               title="Your bank account needs checking again",
               body=f"Parents can still find {school.name}, but can't pay through "
                    f"{PRODUCT_NAME} until {PRODUCT_NAME} confirms the account.",
               url=url, school_id=school.pk, event=event, exclude=event.actor)


def _school_status(event, school):
    """Paused, past due or restored: the owners hear at once, since it decides
    whether staff can work at all."""
    before, after = event.changes["status"]
    label = dict(school._meta.get_field("status").choices).get(after, after)
    notify(owners(school.pk), kind=Kind.SCHOOL_STATUS,
           title=f"{school.name} is now {str(label).lower()}",
           body=f"Changed by {_who(event)}.",
           url=reverse("accounts:settings"), school_id=school.pk, event=event,
           exclude=event.actor)


def _handover(event):
    from apps.accounts.models import RoleHandover

    handover = RoleHandover.objects.select_related("from_user", "branch").filter(
        pk=event.target_id).first()
    if handover is None:
        return
    who = handover.from_user.get_full_name() or handover.from_user.get_username()
    role = handover.get_role_display()
    settings_url = reverse("accounts:settings")
    common = dict(kind=Kind.STAFF, school_id=handover.school_id, branch_id=handover.branch_id,
                  event=event, exclude=event.actor)
    if event.action == "handover.requested":
        notify(owners(handover.school_id), title=f"{who} wants to hand over their {role} role",
               body=f"To {handover.to_name}. It needs your approval.",
               url=settings_url + "#handovers", **common)
    elif event.action in ("handover.approved", "handover.rejected", "handover.declined"):
        outcome = {"handover.approved": "was approved", "handover.rejected": "was not approved",
                   "handover.declined": f"was declined by {handover.to_name}"}[event.action]
        notify([handover.from_user], title=f"Your role handover {outcome}",
               url=settings_url + "#handover", **common)
    elif event.action == "handover.completed":
        notify(owners(handover.school_id),
               title=f"{handover.to_name} is now {role} at {handover.branch.name}",
               body=f"{who}'s account has been switched off.", url=reverse("staff:list"), **common)


RULES = {
    **{action: _handover for action in (
        "handover.requested", "handover.approved", "handover.rejected",
        "handover.declined", "handover.completed")},
    "payment.created": _payment_created,
    "payment.confirmed": lambda e: _payment_status(e, voided=False),
    "payment.voided": lambda e: _payment_status(e, voided=True),
    "paymenttransaction.created": _transaction_created,
    "paymenttransaction.confirmed": lambda e: _transaction_status(e, voided=False),
    "paymenttransaction.voided": lambda e: _transaction_status(e, voided=True),
    "importbatch.committed": lambda e: _import(e, undone=False),
    "importbatch.undone": lambda e: _import(e, undone=True),
    "user.created": lambda e: _staff(e, created=True),
    "user.changed": lambda e: _staff(e, created=False),
    "school.changed": _bank_account,
    "mfa.reset": _security,
    "mfa.recovery_code_used": _security,
    **{action: _ownership for action in _OWNERSHIP_TITLES},
}


def handle(sender, instance, created=False, raw=False, **kwargs):
    """``post_save`` on ``AuditEvent``: tell whoever needs to know."""
    from django.db import transaction

    if raw or not created or not instance.school_id:
        return
    rule = RULES.get(instance.action)
    if rule is None:
        return
    try:
        with transaction.atomic():
            rule(instance)
    except Exception:  # noqa: BLE001 -- a notice must never cost the school its payment
        log.exception("notifications: %s %s was not told", instance.action, instance.target_id)
