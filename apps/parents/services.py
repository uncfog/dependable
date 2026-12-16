"""What the parent screens ask: which schools, which child, what is owed, and paying.

Parents have no tenant, so every read here names the school it is about and goes
through ``all_objects``, or through :func:`as_school`, which runs the shared fee code
as if that school's owner were asking. Nothing here ever lists a school's pupils:
a child is found only by the parent's own details, and only shown once the phone
check has passed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, Decimal

from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.utils import timezone

from apps.core import modules
from apps.core.roles import Role
from apps.core.tenancy import scope_to
from apps.families.models import FamilyMembership
from apps.fees.models import Term
from apps.payments import allocation
from apps.payments.models import (
    Payment,
    PaymentLabel,
    PaymentMethod,
    PaymentSource,
    PaymentStatus,
    PaymentTransaction,
    TransactionKind,
)
from apps.schools.models import School, SchoolStatus
from apps.students import fees
from apps.students.models import Student, StudentStatus
from apps.students.validators import normalise_phone

from .models import (
    CODE_PREFIX,
    LEGACY_CODE_LENGTH,
    PAY_CODE_LENGTH,
    ParentAppSettings,
    ParentLink,
    ParentPayment,
    PayCode,
    SplitRule,
    new_pay_code_body,
    random_code,
)

ZERO = Decimal("0")
MODULE = "parents"


# ===========================================================================
# Schools
# ===========================================================================


def school_takes_parents(school: School) -> bool:
    """Listed and payable: the module is on, the school is open, and the platform
    owner has verified its bank account (``bank_verified_at``)."""
    return (
        school.status in {SchoolStatus.ACTIVE, SchoolStatus.TRIALING}
        and school.bank_verified_at is not None
        and MODULE in modules.enabled_for_school(school.pk)
    )


def _parent_app_schools(query: str = ""):
    """Registered schools offering the parent app: open, module on, matching ``query``."""
    from apps.schools.models import SchoolModule

    schools = School.all_objects.filter(
        status__in=[SchoolStatus.ACTIVE, SchoolStatus.TRIALING],
    )
    decided_on = SchoolModule.all_objects.filter(key=MODULE, enabled=True).values("school_id")
    decided_off = SchoolModule.all_objects.filter(key=MODULE, enabled=False).values("school_id")
    if modules.BY_KEY[MODULE].default_on:
        schools = schools.exclude(pk__in=decided_off)
    else:
        schools = schools.filter(pk__in=decided_on)
    query = (query or "").strip()
    if query:
        for word in query.split():
            schools = schools.filter(Q(name__icontains=word) | Q(town__icontains=word))
    return schools.order_by("name")


def schools_for_parents(query: str = "", limit: int = 20) -> list[School]:
    """Schools a parent may pick and pay: the bank account is verified."""
    return list(_parent_app_schools(query).filter(bank_verified_at__isnull=False)[:limit])


def schools_not_yet_paying(query: str = "", limit: int = 20) -> list[School]:
    """Registered SchoolCord schools a parent can find but not pay yet: their
    bank account has not been verified. Listed so a parent knows the school is
    here; never linked to a pay screen."""
    return list(_parent_app_schools(query).filter(bank_verified_at__isnull=True)[:limit])


def school_by_slug(slug: str) -> School | None:
    school = School.all_objects.filter(slug=slug).first()
    if school is None or not school_takes_parents(school):
        return None
    return school


def split_rule_for(school) -> str:
    row = ParentAppSettings.objects.filter(school=school).first()
    return row.split_rule if row else SplitRule.PROPORTIONAL


# ===========================================================================
# Pay codes
# ===========================================================================


def pay_code_for(student) -> str:
    """The child's pay code, made the first time anybody asks for it."""
    existing = PayCode.objects.filter(student=student).values_list("code", flat=True).first()
    if existing:
        return existing
    for _ in range(20):
        try:
            with transaction.atomic():
                return PayCode.objects.create(
                    student=student, code=f"{CODE_PREFIX}{new_pay_code_body()}"
                ).code
        except IntegrityError:
            # Another request made this child's code first, or the random code was taken.
            existing = PayCode.objects.filter(student=student).values_list(
                "code", flat=True
            ).first()
            if existing:
                return existing
    raise RuntimeError("Could not make a unique pay code.")


def pay_codes_for(students) -> dict[int, str]:
    """``{student_pk: code}`` for many children, making any that are missing."""
    students = list(students)
    codes = dict(
        PayCode.objects.filter(student__in=students).values_list("student_id", "code")
    )
    for student in students:
        if student.pk not in codes:
            codes[student.pk] = pay_code_for(student)
    return codes


def normalise_code(value: str) -> str:
    """``"cd 4f7k2xq"``, ``"CD-4F7K-2XQ"`` or ``"4f7k2xq"`` all read as ``"CD-4F7K2XQ"``.

    Case, spaces, dashes and dots are ignored. The prefix is dropped only from a
    full code (2 + 5 or 2 + 7 characters). That is unambiguous because no 7-character
    code starts with "CD" (``new_pay_code_body``), so a 7-character entry starting
    "CD" can only be an older 5-character code typed with its prefix.
    """
    value = re.sub(r"[^A-Za-z0-9]", "", (value or "")).upper()
    letters = CODE_PREFIX.rstrip("-")
    full = {len(letters) + PAY_CODE_LENGTH, len(letters) + LEGACY_CODE_LENGTH}
    if len(value) in full and value.startswith(letters):
        value = value[len(letters):]
    if len(value) not in {PAY_CODE_LENGTH, LEGACY_CODE_LENGTH}:
        return ""
    return f"{CODE_PREFIX}{value}"


def code_owner(code: str) -> Student | None:
    """The active child a pay code belongs to, whatever their school's state."""
    code = normalise_code(code)
    if not code:
        return None
    row = (
        PayCode.objects.select_related("student__school_class", "student__school")
        .filter(code=code, student__status=StudentStatus.ACTIVE).first()
    )
    return row.student if row is not None else None


def student_for_code(code: str) -> Student | None:
    """The active child a pay code belongs to, at a school that takes parents."""
    student = code_owner(code)
    if student is None or not school_takes_parents(student.school):
        return None
    return student


# ===========================================================================
# Finding a child
# ===========================================================================

#: Words a parent writes before their name that the school's record will not have.
TITLES = {
    "mr", "mrs", "ms", "miss", "dr", "chief", "prof", "engr", "barr", "rev", "pastor",
    "alhaji", "alhaja", "hajia", "mallam", "sir", "madam", "mama", "papa", "lady",
}


def _words(value: str) -> set[str]:
    return {
        word for word in re.findall(r"[a-z]+", (value or "").lower())
        if len(word) > 1 and word not in TITLES
    }


def find_children(school, *, parent_name: str, child_name: str) -> list[Student]:
    """Active children at ``school`` whose names match what the parent typed.

    The child's first name and surname must both be among the words typed, and the
    parent's name must share at least one word with the name the school recorded.
    Nothing is returned for a partial match, so the page can never be used to list
    a school's pupils.
    """
    child_words = _words(child_name)
    parent_words = _words(parent_name)
    if len(child_words) < 2 or not parent_words:
        return []
    candidates = Student.all_objects.filter(school=school, status=StudentStatus.ACTIVE)
    # Narrow in the database by surname, then check the rest here.
    surname_q = Q()
    for word in child_words:
        surname_q |= Q(last_name__iexact=word)
    found = []
    for student in candidates.filter(surname_q).select_related("school_class", "branch"):
        first = _words(student.first_name)
        last = _words(student.last_name)
        if not first or not last:
            continue
        if not (first <= child_words and last <= child_words):
            continue
        if not (_words(student.parent_name) & parent_words):
            continue
        found.append(student)
    return found


def last_digits(phone: str, count: int = 3) -> str:
    digits = normalise_phone(phone)
    return digits[-count:] if len(digits) >= count else ""


def digits_match(student, typed: str) -> bool:
    """Do the typed digits end the number the school has on file for this child?"""
    typed = re.sub(r"\D", "", typed or "")
    if len(typed) != 3:
        return False
    return any(
        last_digits(number) == typed
        for number in (student.parent_phone, student.parent_phone_alt)
        if number
    )


def matched_number(student, typed: str) -> str:
    """The number on file whose last digits were typed, or ``""``."""
    typed = re.sub(r"\D", "", typed or "")
    for number in (student.parent_phone, student.parent_phone_alt):
        if number and len(typed) == 3 and last_digits(number) == typed:
            return normalise_phone(number)
    return ""


def phone_on_file(student, phone: str) -> bool:
    phone = normalise_phone(phone)
    return bool(phone) and phone in {
        normalise_phone(student.parent_phone), normalise_phone(student.parent_phone_alt)
    }


def find_by_phone(school, *, phone: str, first_name: str) -> list[Student]:
    """Active children at ``school`` with ``phone`` on file and that first name.

    The way a parent finds their child without a pay code. The number alone is
    not enough, because anyone can know a parent's number: the child's first name
    must match too, so a stranger with the number learns nothing. Either of the
    child's two numbers on file counts. A child with two first names ("Mary Ada")
    is found by either. Nothing is returned for a partial match.
    """
    phone = normalise_phone(phone)
    typed = _words(first_name)
    if len(phone) < 10 or not typed:
        return []
    # Narrowed in the database by the last four digits, then compared in full,
    # because a number on file may be stored as "0803 111 2345" or "+234...".
    tail = phone[-4:]
    rows = (
        Student.all_objects.filter(school=school, status=StudentStatus.ACTIVE)
        .filter(Q(parent_phone__endswith=tail) | Q(parent_phone_alt__endswith=tail))
        .select_related("school_class", "school", "branch")
    )
    return [
        row for row in rows
        if phone_on_file(row, phone) and typed & _words(row.first_name)
    ]


def siblings_for(student, number: str) -> list[Student]:
    """More of this parent's children at the same school, without a second check.

    Only two sources, both of which a person already vouched for: the families the
    school itself linked the child into, and children with the same number on file
    as the child just proved (the number whose last digits were typed). Never
    surnames or guardian names.
    """
    family_ids = FamilyMembership.all_objects.filter(
        student=student, ended_at__isnull=True
    ).values("family_id")
    by_family = FamilyMembership.all_objects.filter(
        family_id__in=family_ids, ended_at__isnull=True
    ).values("student_id")
    phone = normalise_phone(number)
    same_number = []
    if len(phone) >= 4:
        # Narrowed in the database by the last four digits, then compared in full,
        # because a number on file may be stored as "0803 111 2345" or "+234...".
        tail = phone[-4:]
        for row in Student.all_objects.filter(
            school_id=student.school_id, status=StudentStatus.ACTIVE
        ).filter(Q(parent_phone__endswith=tail) | Q(parent_phone_alt__endswith=tail)):
            if phone_on_file(row, phone):
                same_number.append(row.pk)
    return list(
        Student.all_objects.filter(school_id=student.school_id, status=StudentStatus.ACTIVE)
        .filter(Q(pk__in=by_family) | Q(pk__in=same_number))
        .exclude(pk=student.pk)
        .select_related("school_class")
    )


def link(parent, student, how: str) -> ParentLink:
    existing = ParentLink.objects.filter(
        parent=parent, student=student, ended_at__isnull=True
    ).first()
    if existing:
        return existing
    return ParentLink.objects.create(
        parent=parent, student=student, school_id=student.school_id, how=how
    )


def linked_students(parent) -> list[Student]:
    """The children this parent may see, at schools that still take parents.

    None on a browser that has not passed the child check for this account
    (``parent.locked``, set by the parent views): a phone number is not proof.
    """
    if getattr(parent, "locked", False):
        return []
    students = [
        row.student for row in parent.active_links().select_related(
            "student__school_class", "student__school", "student__branch"
        ).filter(student__status=StudentStatus.ACTIVE)
    ]
    open_schools = {
        s.school_id for s in students if school_takes_parents(s.school)
    }
    return [s for s in students if s.school_id in open_schools]


# ===========================================================================
# What is owed
# ===========================================================================


@dataclass
class ChildBalance:
    student: Student
    position: fees.FeePosition
    #: Reported by a parent or handed in, and not yet checked by the school.
    pending: Decimal = ZERO
    pay_code: str = ""
    components: list = field(default_factory=list)

    @property
    def owed(self) -> Decimal:
        """What is left to pay once the money on its way is counted."""
        return max(self.position.total_owed - self.pending, ZERO)

    @property
    def term(self):
        return self.position.term

    @property
    def paid_this_term(self) -> Decimal:
        return max(self.position.expected - self.position.outstanding, ZERO)


def balances(students, *, with_components: bool = False) -> list[ChildBalance]:
    """Each child's position, loaded as that child's school would see it."""
    students = list(students)
    if not students:
        return []
    pending: dict[int, Decimal] = {}
    for row in (
        Payment.all_objects.filter(
            student__in=students, status=PaymentStatus.PENDING
        ).values("student_id").annotate(total=Sum("amount"))
    ):
        pending[row["student_id"]] = row["total"] or ZERO
    codes = pay_codes_for(students)
    result: dict[int, ChildBalance] = {}
    by_school: dict[int, list[Student]] = {}
    for student in students:
        by_school.setdefault(student.school_id, []).append(student)
    for school_id, group in by_school.items():
        with scope_to(school_id=school_id, role=Role.SCHOOL_OWNER):
            schedule = fees.load(group)
            for student in group:
                position = schedule.position_for(student)
                components = []
                if with_components and position.structure is not None:
                    components = list(position.structure.components.all())
                result[student.pk] = ChildBalance(
                    student=student,
                    position=position,
                    pending=pending.get(student.pk, ZERO),
                    pay_code=codes.get(student.pk, ""),
                    components=components,
                )
    return [result[s.pk] for s in students]


# ===========================================================================
# The order fees are paid in
# ===========================================================================


@dataclass
class FeeLine:
    """One item of a child's fees, and how far the money reaches it."""

    name: str
    amount: Decimal
    #: Covered before this payment: confirmed money and money waiting to be checked.
    before: Decimal = ZERO
    #: Covered once this payment counts.
    after: Decimal = ZERO

    @property
    def state(self) -> str:
        if self.after >= self.amount:
            return "paid" if self.before >= self.amount else "now"
        return "part" if self.after > ZERO else "due"

    @property
    def this_payment(self) -> Decimal:
        return self.after - self.before


def order_fees(items, *, already: Decimal, paying: Decimal = ZERO) -> list[FeeLine]:
    """Fill ``items`` (``[(name, amount), ...]`` in the school's order) with money.

    ``already`` is what has reached them before this payment; ``paying`` is this
    payment. Each item is filled before the next one gets anything, so a part
    payment settles the school's first items first. Pure arithmetic, no database.
    """
    lines = []
    before_left = max(Decimal(already), ZERO)
    after_left = before_left + max(Decimal(paying), ZERO)
    for name, amount in items:
        amount = Decimal(amount)
        if amount <= ZERO:
            continue
        before = min(amount, before_left)
        after = min(amount, after_left)
        before_left -= before
        after_left -= after
        lines.append(FeeLine(name=name, amount=amount, before=before, after=after))
    return lines


def fee_items(child: ChildBalance) -> list[tuple[str, Decimal]]:
    """What a child owes, item by item, in the order the school set.

    Earlier terms first (money always settles the oldest debt first, see
    ``fees.FeePosition``), then this term's items in the order on the fee structure
    (Fees › the class's fee structure, where the school drags them into order), then
    any extra charges. A discount comes off the last items.
    """
    position = child.position
    items: list[list] = []
    if position.arrears > ZERO:
        items.append(["Owed from earlier terms", position.arrears])
    items.extend([c.name, c.amount] for c in child.components)
    if position.adjustment > ZERO:
        items.append(["Extra charges", position.adjustment])
    discount = max(-position.adjustment, ZERO)
    for item in reversed(items):
        if discount <= ZERO:
            break
        if item[0] == "Owed from earlier terms":
            continue
        cut = min(item[1], discount)
        item[1] -= cut
        discount -= cut
    return [(name, amount) for name, amount in items if amount > ZERO]


def fee_lines(child: ChildBalance, paying: Decimal = ZERO) -> list[FeeLine]:
    """``order_fees`` for one child: what is covered now, and after ``paying``."""
    position = child.position
    already = position.paid + max(-position.arrears, ZERO) + child.pending
    return order_fees(fee_items(child), already=already, paying=paying)


def recent_payments(students, limit: int = 5):
    return list(
        Payment.all_objects.filter(student__in=list(students))
        .exclude(status=PaymentStatus.VOID)
        .select_related("student", "term")
        .order_by("-date_paid", "-id")[:limit]
    )


# ===========================================================================
# Paying
# ===========================================================================


class PayError(Exception):
    """Refused. The message is for the parent."""


def plan_shares(school, children: list[ChildBalance], amount: Decimal, *, part: bool) -> dict:
    """``{student_pk: share}`` for a payment of ``amount`` across ``children``.

    Never more than they owe: a parent pays at most each child's balance, less any
    money already waiting for the school to check (``ChildBalance.owed``). In full,
    each child gets what they owe. In part, the amount is shared in proportion to
    what each owes (``allocation.plan_split``), in whole naira.
    """
    if amount <= ZERO:
        raise PayError("Enter an amount to pay.")
    if not children:
        raise PayError("Add a child's pay code first.")
    together = sum((c.owed for c in children), ZERO)
    if together <= ZERO:
        raise PayError("These fees are already fully paid.")
    if amount > together:
        raise PayError(f"Enter an amount between ₦1 and ₦{together:,.0f}.")
    if len(children) == 1:
        return {children[0].student.pk: amount}
    if not part or amount == together:
        return {c.student.pk: c.owed for c in children if c.owed > ZERO}
    split_children = [
        allocation.SplitChild(student=c.student, owed=c.owed, oldest=None)
        for c in children if c.owed > ZERO
    ]
    owing = [c for c in children if c.owed > ZERO]
    return _whole_naira(
        allocation.plan_split(amount, split_children, allocation.SPLIT_PROPORTIONAL),
        owing, amount,
    )


def _whole_naira(shares: dict, children, amount: Decimal) -> dict:
    """Round shares to whole naira, as a parent would write them, keeping the total.

    Each share is rounded down, then the naira that frees go to the largest
    remainders, never past what a child owes. A typed amount with kobo keeps them
    on the first child with room.
    """
    owed = {c.student.pk: c.owed for c in children}
    floors = {pk: share.to_integral_value(rounding=ROUND_FLOOR) for pk, share in shares.items()}
    spare = amount - sum(floors.values(), ZERO)
    for pk in sorted(shares, key=lambda pk: (floors[pk] - shares[pk], pk)):
        if spare >= 1 and floors[pk] + 1 <= owed[pk]:
            floors[pk] += 1
            spare -= 1
    for pk in floors:
        if spare <= ZERO:
            break
        room = owed[pk] - floors[pk]
        give = min(room, spare)
        if give > ZERO:
            floors[pk] += give
            spare -= give
    return {pk: share for pk, share in floors.items() if share > ZERO}


def new_reference() -> str:
    for _ in range(20):
        reference = f"PP-{random_code(6)}"
        if not ParentPayment.objects.filter(reference=reference).exists():
            return reference
    raise RuntimeError("Could not make a unique payment reference.")


@transaction.atomic
def report_transfer(*, school, shares: dict, amount: Decimal, part: bool, parent=None,
                    payer_name: str = "", payer_phone: str = "", date_paid=None,
                    narration: str = "", slip=None, via_code: bool = False,
                    reference: str = "") -> ParentPayment:
    """A parent says they transferred ``amount``. One pending payment per child.

    Each child's payment waits in the school's Pending receipts until the bursar
    finds the transfer in the school's account and confirms it, which is when it
    starts to count toward that child's balance.
    """
    if not shares:
        raise PayError("There is nothing to pay.")
    students = {
        s.pk: s for s in Student.all_objects.filter(
            pk__in=list(shares), school=school, status=StudentStatus.ACTIVE
        ).select_related("branch")
    }
    if set(students) != set(shares):
        raise PayError("One of these children is no longer at the school.")
    if not reference or ParentPayment.objects.filter(reference=reference).exists():
        reference = new_reference()
    report = ParentPayment.objects.create(
        reference=reference,
        school=school,
        parent=parent,
        payer_name=payer_name[:160],
        payer_phone=normalise_phone(payer_phone)[:20],
        amount=amount,
        is_part=part,
        via_code=via_code,
        narration=narration[:40],
    )
    who = payer_name or (parent.name if parent else "") or "a parent"
    count = len(shares)
    note = (
        f"Reported in the parent app by {who}"
        + (f" ({report.payer_phone})" if report.payer_phone else "")
        + f". {report.reference}"
        + (f", one transfer of ₦{amount:,.0f} for {count} children" if count > 1 else "")
        + "."
    )
    date_paid = date_paid or timezone.localdate()
    for pk, share in shares.items():
        student = students[pk]
        term = Term.all_objects.filter(branch_id=student.branch_id, is_current=True).first()
        if term is None:
            raise PayError(f"{student.branch.name} has no current term to pay into yet.")
        fields = {
            "school_id": student.school_id,
            "branch_id": student.branch_id,
            "amount": share,
            "date_paid": date_paid,
            "method": PaymentMethod.TRANSFER,
            "reference": (narration or report.reference)[:120],
            "source": PaymentSource.PARENT,
            "status": PaymentStatus.PENDING,
            "note": note[:250],
        }
        # The one-child transaction first, carrying who paid, so the bursar's
        # notification (written as the payment saves) can name them.
        txn = PaymentTransaction.all_objects.create(
            kind=TransactionKind.INDIVIDUAL, payer_name=who[:160], **fields
        )
        payment = Payment(
            transaction=txn, student=student, term=term,
            label=PaymentLabel.SCHOOL_FEES, **fields,
        )
        if slip is not None:
            # One slip for the whole transfer: stored once, shown on every child's row.
            first = report.child_payments().first()
            payment.receipt = first.receipt.name if first is not None else slip
        payment.save()
        report.payments.add(payment)
    return report


# ===========================================================================
# Phone numbers parents find their child by (the staff side)
# ===========================================================================


def usable_phone(value: str) -> str:
    """The local form of a Nigerian mobile number, or ``""`` if it isn't one."""
    from .signin import valid_phone

    return valid_phone(value or "")


def unreachable(students) -> list[Student]:
    """Of ``students``, the active ones no parent can find by phone.

    Neither number on file reads as a Nigerian mobile: blank, too short, a
    landline, a typo. Read in one query; the check itself is in Python because
    numbers are stored however the school typed them.
    """
    rows = students.filter(status=StudentStatus.ACTIVE).select_related("school_class")
    return [
        row for row in rows.order_by("school_class__name", "last_name", "first_name")
        if not (usable_phone(row.parent_phone) or usable_phone(row.parent_phone_alt))
    ]


def request_candidates(request, students, limit: int = 3) -> list[Student]:
    """The children a parent's number request most likely means.

    Any word of the typed name against the child's first name or surname, in the
    class the parent picked if they picked one. Staff choose; nothing is saved
    from this alone.
    """
    words = _words(request.child_name)
    if not words:
        return []
    rows = students.filter(status=StudentStatus.ACTIVE)
    if request.school_class_id:
        rows = rows.filter(school_class_id=request.school_class_id)
    named = Q()
    for word in words:
        named |= Q(first_name__icontains=word) | Q(last_name__icontains=word)
    scored = []
    for row in rows.filter(named).select_related("school_class"):
        score = len(words & (_words(row.first_name) | _words(row.last_name)))
        if score:
            scored.append((-score, row.last_name, row.first_name, row))
    return [row for *_, row in sorted(scored, key=lambda item: item[:3])[:limit]]


def save_parent_phone(student, phone: str, *, field: str) -> None:
    """Write one of a child's two numbers, and log it.

    ``field`` is ``parent_phone`` or ``parent_phone_alt``. Logged because the
    number decides who can find the child and their balance.
    """
    from apps.audit.models import Category
    from apps.audit.recording import record

    assert field in ("parent_phone", "parent_phone_alt")
    before = getattr(student, field)
    setattr(student, field, phone)
    student.save(update_fields=[field, "updated_at"])
    record(
        action="student.parent_phone_changed", category=Category.ACCESS,
        target_type="student", target_id=student.pk, target_label=student.full_name,
        school_id=student.school_id, branch_id=student.branch_id,
        changes={field: [before, phone]},
    )


def save_requested_number(number_request, student, user) -> str:
    """Save a parent's requested number to ``student``. Returns the field used.

    The second number, so the number the school already had stays; the first if
    the child has none at all.
    """
    from .models import NumberRequestStatus

    field = "parent_phone_alt" if (student.parent_phone or "").strip() else "parent_phone"
    save_parent_phone(student, number_request.phone, field=field)
    number_request.status = NumberRequestStatus.SAVED
    number_request.student = student
    number_request.handled_by = user
    number_request.handled_at = timezone.now()
    number_request.save(update_fields=["status", "student", "handled_by", "handled_at", "updated_at"])
    return field


def tell_bursar_about(number_request) -> None:
    """Notify the campus's bursars of a parent asking to be added.

    The bursar is who parents call about fees, and holds edit_parent_phones. A
    campus with no bursar tells its principal and the owners instead.
    """
    from django.urls import reverse

    from apps.notifications.delivery import campus_everyone, campus_staff, notify
    from apps.notifications.models import Kind

    school_id, branch_id = number_request.school_id, number_request.branch_id
    people = campus_staff(school_id, branch_id, roles=(Role.BURSAR,))
    if not people:
        people = campus_everyone(school_id, branch_id)
    klass = number_request.school_class
    notify(
        people, kind=Kind.PARENT_NUMBER,
        title=f"A parent asked to be added for {number_request.child_name}"[:160],
        body=f"{number_request.phone_display}" + (f" · {klass.display_name}" if klass else ""),
        url=reverse("parent_app:phones"), school_id=school_id, branch_id=branch_id,
    )
