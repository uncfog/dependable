"""Applying changes made offline, once each, as if they were made just now.

Every action is checked again by the same forms the screens use (``RecordForm``,
``StudentForm``, ``ClassForm``, ``StudentFeeAdjustmentForm``), under the signed-in
user's own tenant scope and capabilities. Nothing a device says is trusted: not
its role, not its school, not its balances.

Rules:

* **Idempotent.** The device's action UUID is the key. An action already applied
  returns what it created the first time. One that was refused is checked again,
  so fixing the cause (setting a current term, say) and tapping Retry works.
* **Payments are only ever added.** Two devices recording for the same child both
  land. (The payment screen's own rule still applies: the same person entering an
  identical payment within a few minutes is taken as one entry.)
* **Edits merge field by field.** A field the server has not changed since the
  device last saw it takes the device's value. A field changed in both places is
  decided by last write: the device's time against the record's last change. The
  losing value is kept in a ``SyncConflict`` for the school admin to review.
* **The server wins on terms and deletions.** A payment made in a term that has
  since moved on, a discount for a closed term, or an edit to a record that is
  gone, is refused and reported as a conflict.
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass, field

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.academics.forms import ClassForm
from apps.academics.models import Class
from apps.core.permissions import Capability, has_capability
from apps.fees.forms import StudentFeeAdjustmentForm
from apps.fees.models import Term
from apps.payments import allocation
from apps.payments.record import RecordForm
from apps.schools.models import Branch
from apps.students.forms import StudentForm
from apps.students.models import Student, StudentStatus

from .models import ActionStatus, ConflictKind, SyncAction, SyncConflict

#: The most actions one request may carry. The device sends the rest next time.
MAX_BATCH = 50


class Rejected(Exception):
    def __init__(self, message: str, *, conflict: dict | None = None, retry: dict | None = None):
        super().__init__(message)
        self.message = message
        #: What the device should add to the action's data if the person taps Retry.
        self.retry = retry or {}
        self.conflict = conflict


@dataclass
class Context:
    user: object
    device_id: str
    action_id: uuid.UUID
    created_at: dt.datetime | None
    conflicts: list = field(default_factory=list)


def version_of(obj) -> int:
    """The record's server version: its last change, in microseconds."""
    return int(obj.updated_at.timestamp() * 1_000_000) if obj.updated_at else 0


def _errors(form) -> str:
    parts = []
    for name, errors in form.errors.items():
        label = form.fields[name].label if name in form.fields else ""
        for error in errors:
            parts.append(f"{label}: {error}" if label and name != "__all__" else str(error))
    return " ".join(parts)[:500] or "That change didn't pass the checks."


def _plain(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if hasattr(value, "pk"):
        return str(value.pk)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value).strip()


# -- references to records the device made offline ----------------------------


def resolve(ref, user, *, what: str):
    """An id the server knows, or ``"local:<uuid>"`` for a record made offline."""
    text = str(ref or "")
    if text.startswith("local:"):
        try:
            source = uuid.UUID(text[6:])
        except ValueError:
            raise Rejected(f"The {what} this was for is not recognised.")
        made = SyncAction.all_objects.filter(client_id=source, school_id=user.school_id).first()
        if made is not None and made.status == ActionStatus.REJECTED:
            raise Rejected(f"The {what} this was for wasn't saved. Fix it in Waiting to sync, then tap Retry here.")
        if made is None or "id" not in made.result:
            raise Rejected(f"The {what} this was for hasn't reached the server yet. It will be sent first.")
        return made.result["id"]
    if not text.isdigit():
        raise Rejected(f"The {what} this was for is not recognised.")
    return int(text)


# -- one per kind -------------------------------------------------------------


def _record_payment(data, ctx):
    user = ctx.user
    student_id = resolve(data.get("student"), user, what="student")
    # Tenant-scoped: another school's child, or another campus's for campus staff, is not found.
    student = Student.objects.select_related("branch").filter(pk=student_id).first()
    if student is None:
        raise Rejected("That student is no longer on this school's roll, so the payment wasn't saved.",
                       conflict={"kind": ConflictKind.GONE, "target_type": "students.Student",
                                 "target_id": student_id})
    current = Term.objects.filter(branch_id=student.branch_id, is_current=True).first()
    seen = str(data.get("term") or "")
    if current is not None and seen and seen != str(current.pk) and not data.get("allow_term_change"):
        raise Rejected(
            f"The current term changed to {current.name} after this payment was recorded. "
            f"Tap Retry to credit it to {current.name}.",
            conflict={"kind": ConflictKind.TERM_CHANGED, "target_type": "students.Student",
                      "target_id": student.pk, "target_label": student.full_name,
                      "server_value": current.name},
            retry={"allow_term_change": True},
        )
    form = RecordForm(
        {
            "children": [str(student.pk)],
            "amount": str(data.get("amount") or ""),
            "method": data.get("method") or "",
            "reference": data.get("reference") or "",
            "date_paid": data.get("date_paid") or "",
            "label": data.get("label") or "school_fees",
            "note": (data.get("note") or "")[:250],
            "share_mode": "",
        },
        user=user,
    )
    if not form.is_valid():
        raise Rejected(_errors(form))
    try:
        _txn, payments, repeated = form.save(confirm=bool(data.get("confirm")))
    except allocation.AllocationError as refused:
        raise Rejected(str(refused)[:500])
    return {
        "payment_ids": [p.pk for p in payments],
        "receipt_numbers": [p.receipt_number for p in payments],
        "status": payments[0].status if payments else "",
        "repeated": repeated,
    }, ("Matched an identical payment you had just recorded, so it was not added twice." if repeated else "")


STUDENT_FIELDS = (
    "school_class", "admission_number", "first_name", "last_name", "other_names", "sex",
    "date_of_birth", "date_admitted", "status", "parent_name", "parent_phone",
    "parent_phone_alt", "parent_email", "address",
)
CLASS_FIELDS = ("branch", "name", "level", "year_in_level", "stream", "is_active")


def _form_data(obj, fields) -> dict:
    data = {}
    for name in fields:
        value = getattr(obj, f"{name}_id", None) if hasattr(obj, f"{name}_id") else getattr(obj, name)
        if isinstance(value, bool):
            data[name] = "on" if value else ""
        else:
            data[name] = _plain(value)
    return data


def _merge(obj, fields, data, ctx, *, target_type, label):
    """The device's changes laid over the record as it is now, field by field."""
    changes = data.get("changes") or {}
    base = data.get("base") or {}
    current = _form_data(obj, fields)
    merged = dict(current)
    client_time = ctx.created_at or timezone.now()
    for name, new in changes.items():
        if name not in fields:
            continue
        if name in ("school_class", "branch") and str(new).startswith("local:"):
            new = resolve(new, ctx.user, what="class")
        new_text = _plain(new) if not isinstance(new, bool) else ("on" if new else "")
        now_text = current[name]
        was_text = _plain(base.get(name)) if name in base else now_text
        if isinstance(base.get(name), bool):
            was_text = "on" if base[name] else ""
        if now_text == was_text or now_text == new_text:
            merged[name] = new_text
            continue
        offline_wins = client_time > obj.updated_at
        if offline_wins:
            merged[name] = new_text
        ctx.conflicts.append({
            "kind": ConflictKind.FIELD, "target_type": target_type, "target_id": obj.pk,
            "target_label": label, "field": name, "offline_value": new_text, "server_value": now_text,
            "kept": "offline" if offline_wins else "server",
            "message": (
                f"{label}: {name.replace('_', ' ')} was changed on another device too. "
                + ("The offline change was made later, so it replaced "
                   f"\u201c{now_text or 'blank'}\u201d." if offline_wins
                   else f"The other change was later, so \u201c{new_text or 'blank'}\u201d was not kept.")
            ),
        })
    return merged


def _save_student(form, ctx):
    student = form.save()
    return {"id": student.pk, "version": version_of(student), "admission_number": student.admission_number}


def _add_student(data, ctx):
    values = {name: data.get(name, "") for name in STUDENT_FIELDS}
    if values.get("school_class"):
        values["school_class"] = resolve(values["school_class"], ctx.user, what="class")
    values["status"] = values.get("status") or StudentStatus.ACTIVE
    values["date_admitted"] = values.get("date_admitted") or timezone.localdate().isoformat()
    form = StudentForm(data=values)
    if not form.is_valid():
        raise Rejected(_errors(form))
    return _save_student(form, ctx), ""


def _edit_student(data, ctx):
    pk = resolve(data.get("id"), ctx.user, what="student")
    student = Student.objects.filter(pk=pk).first()
    if student is None:
        raise Rejected("That student was removed on the server, so this edit wasn't saved.",
                       conflict={"kind": ConflictKind.GONE, "target_type": "students.Student", "target_id": pk})
    merged = _merge(student, STUDENT_FIELDS, data, ctx, target_type="students.Student", label=student.full_name)
    form = StudentForm(data=merged, instance=student)
    if not form.is_valid():
        raise Rejected(_errors(form))
    return _save_student(form, ctx), ""


def _class_defaults(values, user):
    if not values.get("branch"):
        if getattr(user, "branch_id", None):
            values["branch"] = str(user.branch_id)
        else:
            branches = list(Branch.objects.filter(is_active=True).values_list("pk", flat=True)[:2])
            if len(branches) == 1:
                values["branch"] = str(branches[0])
    return values


def _add_class(data, ctx):
    values = {name: data.get(name, "") for name in CLASS_FIELDS}
    values["is_active"] = "on" if data.get("is_active", True) else ""
    form = ClassForm(data=_class_defaults(values, ctx.user))
    if not form.is_valid():
        raise Rejected(_errors(form))
    klass = form.save()
    return {"id": klass.pk, "version": version_of(klass)}, ""


def _edit_class(data, ctx):
    pk = resolve(data.get("id"), ctx.user, what="class")
    klass = Class.objects.filter(pk=pk).first()
    if klass is None:
        raise Rejected("That class was removed on the server, so this edit wasn't saved.",
                       conflict={"kind": ConflictKind.GONE, "target_type": "academics.Class", "target_id": pk})
    merged = _merge(klass, CLASS_FIELDS, data, ctx, target_type="academics.Class", label=klass.display_name)
    form = ClassForm(data=merged, instance=klass)
    if not form.is_valid():
        raise Rejected(_errors(form))
    klass = form.save()
    return {"id": klass.pk, "version": version_of(klass)}, ""


def _add_adjustment(data, ctx):
    pk = resolve(data.get("student"), ctx.user, what="student")
    student = Student.objects.filter(pk=pk).first()
    if student is None:
        raise Rejected("That student is no longer on this school's roll, so the discount wasn't saved.",
                       conflict={"kind": ConflictKind.GONE, "target_type": "students.Student", "target_id": pk})
    term_id = data.get("term")
    term = Term.objects.filter(pk=term_id, branch_id=student.branch_id).first() if term_id else \
        Term.objects.filter(branch_id=student.branch_id, is_current=True).first()
    if term is None:
        raise Rejected("That term no longer exists on the server, so the discount wasn't saved.",
                       conflict={"kind": ConflictKind.GONE, "target_type": "fees.Term", "target_id": term_id or ""})
    if term.is_past:
        raise Rejected(
            f"{term.name} has closed, so its fees are locked and the discount wasn't saved.",
            conflict={"kind": ConflictKind.TERM_CLOSED, "target_type": "fees.Term", "target_id": term.pk,
                      "target_label": f"{student.full_name}, {term.name}"},
        )
    form = StudentFeeAdjustmentForm(
        data={"term": str(term.pk), "kind": data.get("kind") or "", "amount": str(data.get("amount") or ""),
              "description": (data.get("description") or "")[:250]},
        student=student,
    )
    if not form.is_valid():
        raise Rejected(_errors(form))
    form.instance.created_by = ctx.user
    adjustment = form.save()
    return {"id": adjustment.pk}, ""


#: What each kind may do, and who may do it.
KINDS = {
    "record_payment": (Capability.RECORD_PAYMENTS, _record_payment),
    "add_student": (Capability.MANAGE_STUDENTS, _add_student),
    "edit_student": (Capability.MANAGE_STUDENTS, _edit_student),
    "add_class": (Capability.MANAGE_ACADEMICS, _add_class),
    "edit_class": (Capability.MANAGE_ACADEMICS, _edit_class),
    "add_adjustment": (Capability.MANAGE_FEES, _add_adjustment),
}


# -- the loop -----------------------------------------------------------------


def _answer(action_id, status, message="", result=None, repeat=False) -> dict:
    return {"id": str(action_id), "status": status, "message": message, "result": result or {}, "repeat": repeat}


def _conflict_rows(ctx, action, rows):
    for row in rows:
        SyncConflict.all_objects.create(
            school_id=ctx.user.school_id, branch_id=getattr(ctx.user, "branch_id", None),
            action=action, user=ctx.user,
            kind=row["kind"], target_type=row.get("target_type", ""), target_id=str(row.get("target_id", ""))[:40],
            target_label=str(row.get("target_label", ""))[:160], field=row.get("field", ""),
            offline_value=str(row.get("offline_value", ""))[:500], server_value=str(row.get("server_value", ""))[:500],
            kept=row.get("kept", "server"), message=str(row.get("message") or "")[:500],
        )


def process_one(user, device_id: str, raw: dict) -> dict:
    try:
        action_id = uuid.UUID(str(raw.get("id")))
    except (TypeError, ValueError, AttributeError):
        return _answer(raw.get("id") if isinstance(raw, dict) else "", ActionStatus.REJECTED,
                       "This change has no valid id, so it was not saved.")
    kind = raw.get("kind")
    data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
    if kind not in KINDS:
        return _answer(action_id, ActionStatus.REJECTED, "This kind of change can't be saved from offline.")
    created_at = parse_datetime(str(raw.get("created_at") or "")) if raw.get("created_at") else None
    if created_at is not None and timezone.is_naive(created_at):
        created_at = timezone.make_aware(created_at, dt.timezone.utc)
    if created_at is not None and created_at > timezone.now() + dt.timedelta(minutes=5):
        created_at = timezone.now()  # a device clock running fast never wins every conflict

    with transaction.atomic():
        row = SyncAction.all_objects.select_for_update().filter(client_id=action_id).first()
        if row is not None:
            if row.user_id != user.pk:
                return _answer(action_id, ActionStatus.REJECTED, "This change id was already used.")
            if row.status == ActionStatus.APPLIED:
                return _answer(action_id, ActionStatus.APPLIED, row.message, row.result, repeat=True)
            row.attempts += 1
            row.payload = data  # a retry may carry the person's answer (e.g. allow_term_change)
        else:
            try:
                with transaction.atomic():
                    row = SyncAction.all_objects.create(
                        school_id=user.school_id, branch_id=getattr(user, "branch_id", None),
                        client_id=action_id, user=user, device_id=device_id[:64], kind=kind,
                        payload=data, client_created_at=created_at, status=ActionStatus.REJECTED,
                    )
            except IntegrityError:
                # The same change arriving on two connections at once: the other one has it.
                return _answer(action_id, ActionStatus.APPLIED, "Already received.", repeat=True)

        capability, handler = KINDS[kind]
        ctx = Context(user=user, device_id=device_id, action_id=action_id, created_at=created_at)
        try:
            if not has_capability(user, capability):
                raise Rejected("Your role doesn't allow this change, so it wasn't saved.")
            with transaction.atomic():
                result, message = handler(data, ctx)
        except Rejected as refused:
            row.status = ActionStatus.REJECTED
            row.message = refused.message[:500]
            row.result = {}
            row.save()
            if refused.conflict and not row.conflicts.exists():
                _conflict_rows(ctx, row, [{**refused.conflict, "kept": "server", "message": refused.message}])
            return _answer(action_id, ActionStatus.REJECTED, row.message,
                           {"conflict": bool(refused.conflict), "retry": refused.retry})
        if ctx.conflicts:
            _conflict_rows(ctx, row, ctx.conflicts)
            result["conflicts"] = [c["message"] for c in ctx.conflicts]
        row.status = ActionStatus.APPLIED
        row.message = message[:500]
        row.result = result
        row.save()
        return _answer(action_id, ActionStatus.APPLIED, row.message, result)


def process(user, device_id: str, actions) -> list[dict]:
    """Apply ``actions`` in the order given. One refused doesn't stop the rest."""
    if not isinstance(actions, list):
        return []
    return [process_one(user, device_id, raw if isinstance(raw, dict) else {}) for raw in actions[:MAX_BATCH]]
