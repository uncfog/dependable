"""The parent pay flow (design/schoolcord-prototype.html, screens 2 to 5).

1 Pick your child's school → 2 Find your child: the parent's phone number and the
child's first name (brothers and sisters with the same number come too), or the
pay code from the fee slip → 3 Pay: the school's bank details, the
code for the narration, the parent's name and phone, "I've made the transfer" →
4 The receipt, pending until the school confirms the money arrived.

Parents have no account and no sign-in. A child is found by the number the school
has on file plus the child's first name, or by the pay code the school gave the
family, and only that family's children are shown.
No page lists a school's children. Codes are looked up under rate limits by
address, by visit and by phone (``signin.PAYCODE_*``).

The codes typed in this visit are kept in the session (``BASKET_KEY``), for one
school at a time. Every page here belongs to no member of staff, so
``public_preview`` keeps the staff shell off even where staff are signed in.

Older URLs (sign-in, find-child-by-name, home, the old pay steps) redirect here.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from django.http import Http404
from django.shortcuts import redirect, render
from django.views import View

from apps.core.branding import PRODUCT_NAME
from apps.core.ratelimit import client_ip
from apps.payments.forms import validate_receipt_upload
from apps.schools.models import School
from apps.students.models import Student, StudentStatus

from . import matching, services, signin
from .models import NumberRequest, NumberRequestStatus, ParentPayment, ParentPaymentStatus

ZERO = Decimal("0")
BASKET_KEY = "parent_basket"
#: What a phone look-up that found nothing was typed with, to fill the
#: "Ask the school to add my number" form.
LOOKUP_KEY = "parent_lookup"
PAYER_KEY = "parent_payer"
NARRATION_KEY = "parent_narration"
RECEIPTS_KEY = "parent_receipts"
#: Brothers and sisters paid together in one transfer. Plenty for a family.
MAX_CHILDREN = 8

WRONG_CODE = "We couldn't find that code. Check your child's fee slip or ask the school office."
NO_MATCH = "We couldn't find your child with that number and name."
BAD_PHONE = "Enter a phone number like 0803 123 4567."
TOO_MANY_ASKS = "Too many requests. Please call the school office."
TOO_MANY = "Too many codes tried. Wait a while and try again, or ask the school office."


def naira(amount) -> str:
    amount = Decimal(amount or 0)
    if amount == amount.to_integral_value():
        return f"₦{amount:,.0f}"
    return f"₦{amount:,.2f}"


def parse_amount(value) -> Decimal:
    """A typed amount: "₦50,000" or "50000". Anything negative reads as nothing."""
    if "-" in str(value or ""):
        return ZERO
    cleaned = re.sub(r"[^\d.]", "", str(value or ""))
    try:
        amount = Decimal(cleaned) if cleaned else ZERO
    except InvalidOperation:
        return ZERO
    return amount.quantize(Decimal("0.01")) if amount > ZERO else ZERO


def term_words(term) -> dict:
    """``{"term": "First term", "session": "2026/2027"}`` for the copy."""
    if term is None:
        return {"term": "This term", "session": ""}
    return {"term": term.get_sequence_display().capitalize(), "session": term.academic_year}


class ParentPage(View):
    """A parent screen: public, no sign-in, never the staff shell."""

    template_name = ""
    page_title = "Pay school fees"

    def render(self, request, context=None, status=200):
        context = dict(context or {})
        context["public_preview"] = True
        context.setdefault("page_title", self.page_title)
        return render(request, self.template_name, context, status=status)


# ===========================================================================
# The basket: the children whose codes were typed on this visit
# ===========================================================================


def basket(request) -> tuple[School | None, list[Student]]:
    data = request.session.get(BASKET_KEY) or {}
    school = School.all_objects.filter(pk=data.get("school")).first() if data else None
    if school is None or not services.school_takes_parents(school):
        return None, []
    ids = list(data.get("ids") or [])
    found = {
        s.pk: s for s in Student.all_objects.filter(
            pk__in=ids, school=school, status=StudentStatus.ACTIVE,
        ).select_related("school_class", "school", "branch")
    }
    return school, [found[pk] for pk in ids if pk in found]


def add_to_basket(request, student) -> None:
    data = request.session.get(BASKET_KEY) or {}
    if data.get("school") != student.school_id:
        data = {"school": student.school_id, "ids": []}
    if student.pk not in data["ids"]:
        data["ids"] = (data["ids"] + [student.pk])[-MAX_CHILDREN:]
    request.session[BASKET_KEY] = data


def _session_key(request) -> str:
    if not request.session.session_key:
        request.session.save()
    return request.session.session_key


def look_up_phone(request, school, phone_typed: str, first_name: str):
    """The children found by the parent's phone and one child's first name.

    Returns ``(children, error, status)``. Every attempt counts against the same
    address and visit limits as a pay code, and against the number itself, so
    names cannot be guessed against one parent's number. The proven child comes
    first, then their brothers and sisters at the school who still owe something:
    children with the same number on file, or in a family the school linked
    (``siblings_for``).
    """
    phone = signin.valid_phone(phone_typed)
    if not phone:
        return [], BAD_PHONE, 400
    allowed = (
        signin.PAYCODE_CLIENT.allow(client_ip(request))
        and signin.PAYCODE_SESSION.allow(_session_key(request))
        and signin.FIND_PHONE.allow(phone)
    )
    if not allowed:
        return [], TOO_MANY, 429
    found = services.find_by_phone(school, phone=phone, first_name=first_name)
    if not found:
        return [], NO_MATCH, 404
    children = list(found)
    siblings = [s for s in services.siblings_for(found[0], phone) if s not in children]
    # Only brothers and sisters who still owe something come along: a paid-up
    # child on the pay screen is one more thing to remove.
    children += [child.student for child in services.balances(siblings) if child.owed > ZERO]
    return children[:MAX_CHILDREN], "", 200


def look_up_code(request, code: str):
    """The child a typed code belongs to, under every look-up limit.

    Returns ``(student, error, status)``. The limits count each attempt by address,
    by visit, and by phone once the parent has given one on the pay screen.
    """
    payer_phone = (request.session.get(PAYER_KEY) or {}).get("phone", "")
    allowed = (
        signin.PAYCODE_CLIENT.allow(client_ip(request))
        and signin.PAYCODE_SESSION.allow(_session_key(request))
        and (not payer_phone or signin.PAYCODE_PHONE.allow(payer_phone))
    )
    if not allowed:
        return None, TOO_MANY, 429
    student = services.code_owner(code)
    if student is None:
        return None, WRONG_CODE, 404
    return student, "", 200


# ===========================================================================
# Old addresses
# ===========================================================================


class StartView(ParentPage):
    """``/parents/``: straight to picking the school."""

    def get(self, request):
        return redirect("parents:find_school")


class RetiredView(View):
    """Sign-in, find-child-by-name, home and the old pay steps: no longer used.

    Parents pay with the school's pay code and no account. Anything left of a
    signed-in parent's session is cleared, and they land on the new flow.
    """

    to = "parents:find_school"

    def dispatch(self, request, *args, **kwargs):
        signin.sign_out(request)
        if self.to == "parents:school" and kwargs.get("slug"):
            return redirect("parents:school", slug=kwargs["slug"])
        return redirect(self.to)


# ===========================================================================
# 2 Pick your child's school
# ===========================================================================


class FindSchoolView(ParentPage):
    template_name = "parents/find_school.html"
    page_title = "Pick your child's school"

    def get(self, request):
        query = request.GET.get("q", "").strip()[:80]
        schools = services.schools_for_parents(query, limit=200)
        waiting = services.schools_not_yet_paying(query, limit=50)
        return self.render(request, {
            "query": query,
            "schools": schools,
            "waiting_schools": waiting,
            "not_found": bool(query) and not schools and not waiting,
        })


# ===========================================================================
# 3 Enter the pay code
# ===========================================================================


class SchoolCodeView(ParentPage):
    """Find your child at the school the parent picked.

    By the parent's phone number and the child's first name, or, with
    ``?with=code``, by the pay code from the fee slip.
    """

    template_name = "parents/code.html"
    page_title = "Find your child"

    def _school(self, slug) -> School:
        school = services.school_by_slug(slug)
        if school is None:
            raise Http404("That school is not taking payments here.")
        return school

    def _context(self, request, school, **extra):
        current, children = basket(request)
        payer = request.session.get(PAYER_KEY) or {}
        extra.setdefault("how", "code" if request.GET.get("with") == "code" else "phone")
        extra.setdefault("phone_typed", payer.get("phone_typed", ""))
        return {
            "school": school,
            "children": children if current == school else [],
            **extra,
        }

    def get(self, request, slug):
        school = self._school(slug)
        return self.render(request, self._context(request, school))

    def post(self, request, slug):
        school = self._school(slug)
        if request.POST.get("how") == "phone":
            return self._by_phone(request, school)
        code = request.POST.get("code", "")[:40]
        student, error, status = look_up_code(request, code)
        if student is not None and student.school_id != school.pk:
            # Another school's code reads as no code at all: say nothing about it.
            student, error, status = None, WRONG_CODE, 404
        if student is None:
            return self.render(
                request, self._context(request, school, how="code", error=error, typed=code),
                status=status,
            )
        add_to_basket(request, student)
        return redirect("parents:pay")

    def _by_phone(self, request, school):
        phone_typed = request.POST.get("phone", "").strip()[:20]
        first_name = request.POST.get("first_name", "").strip()[:80]
        children, error, status = look_up_phone(request, school, phone_typed, first_name)
        if not children:
            if status == 404:
                request.session[LOOKUP_KEY] = {
                    "school": school.pk, "phone": phone_typed, "first_name": first_name,
                }
            return self.render(
                request,
                self._context(request, school, how="phone", error=error,
                              phone_typed=phone_typed, first_name=first_name,
                              can_ask=status == 404),
                status=status,
            )
        for child in children:
            add_to_basket(request, child)
        # The number they found their child with is the one they pay from, most
        # likely: it fills the pay screen's phone field, which they can change.
        payer = request.session.get(PAYER_KEY) or {}
        if not payer.get("phone"):
            request.session[PAYER_KEY] = {
                **payer, "phone": signin.valid_phone(phone_typed), "phone_typed": phone_typed,
            }
        return redirect("parents:pay")


class AskNumberView(ParentPage):
    """"Ask the school to add my number", after a phone look-up found nothing.

    The child's name, their class and the parent's number go to the campus's
    bursar as a task (Parent app › Parent phone numbers), where one tap saves the
    number as that child's second number. Nothing about any child is shown here,
    and the parent is told nothing about whether the name matched anyone.
    """

    template_name = "parents/ask_number.html"
    page_title = "Ask the school to add your number"

    def _school(self, slug) -> School:
        school = services.school_by_slug(slug)
        if school is None:
            raise Http404("That school is not taking payments here.")
        return school

    def _classes(self, school):
        from apps.academics.models import Class

        return list(
            Class.all_objects.filter(
                branch__school=school, is_active=True, students__status=StudentStatus.ACTIVE,
            ).distinct().select_related("branch").order_by("branch__name", "level", "year_in_level", "name")
        )

    def _context(self, request, school, **extra):
        typed = request.session.get(LOOKUP_KEY) or {}
        if typed.get("school") != school.pk:
            typed = {}
        return {
            "school": school,
            "classes": self._classes(school),
            "child_name": typed.get("first_name", ""),
            "phone_typed": typed.get("phone", ""),
            **extra,
        }

    def get(self, request, slug):
        school = self._school(slug)
        return self.render(request, self._context(request, school))

    def post(self, request, slug):
        school = self._school(slug)
        child_name = " ".join(request.POST.get("child_name", "").split())[:160]
        class_id = request.POST.get("school_class", "")
        phone_typed = request.POST.get("phone", "").strip()[:20]
        phone = signin.valid_phone(phone_typed)
        classes = self._classes(school)
        chosen = next((k for k in classes if str(k.pk) == class_id), None)
        errors = {}
        if len(child_name) < 2:
            errors["child_name"] = "Enter your child's name."
        if chosen is None:
            errors["school_class"] = "Pick your child's class."
        if not phone:
            errors["phone"] = BAD_PHONE
        typed = {"child_name": child_name, "phone_typed": phone_typed, "chosen": class_id}
        if errors:
            return self.render(request, self._context(request, school, errors=errors, **typed), status=400)
        if not (signin.ASK_PHONE.allow(phone) and signin.ASK_CLIENT.allow(client_ip(request))):
            return self.render(
                request, self._context(request, school, errors={"form": TOO_MANY_ASKS}, **typed), status=429,
            )
        already = NumberRequest.all_objects.filter(
            school=school, phone=phone, child_name__iexact=child_name,
            status=NumberRequestStatus.OPEN,
        ).exists()
        if not already:
            number_request = NumberRequest.all_objects.create(
                school=school, branch=chosen.branch, school_class=chosen,
                child_name=child_name, phone=phone,
            )
            services.tell_bursar_about(number_request)
        request.session.pop(LOOKUP_KEY, None)
        return self.render(request, {"school": school, "sent": True})


class PayCodeView(ParentPage):
    """``/parents/code/``: a pay code typed without picking the school first."""

    template_name = "parents/code.html"
    page_title = "Enter your child's pay code"

    def get(self, request):
        return self.render(request, {"school": None, "how": "code"})

    def post(self, request):
        code = request.POST.get("code", "")[:40]
        student, error, status = look_up_code(request, code)
        if student is not None and not services.school_takes_parents(student.school):
            # A real code: say whose, and why it cannot be paid yet, rather than
            # "not found", which would send the family back to a correct slip.
            error = (
                f"This code is for {student.school.name}. They are not taking payments "
                f"through {PRODUCT_NAME} yet. Please pay the school directly for now."
            )
            student, status = None, 409
        if student is None:
            return self.render(
                request, {"school": None, "how": "code", "error": error, "typed": code}, status=status,
            )
        add_to_basket(request, student)
        return redirect("parents:pay")


# ===========================================================================
# 4 Pay
# ===========================================================================


def _child_card(child) -> dict:
    lines = services.fee_lines(child)
    total = sum((line.amount for line in lines), ZERO)
    paid = max(total - child.position.total_owed, ZERO)
    return {
        "child": child,
        "lines": lines,
        "total": total,
        "paid": paid,
        "pending": child.pending,
        "due": child.owed,
        "percent": int(paid * 100 / total) if total > ZERO else 0,
        **term_words(child.term),
    }


def _narration(request, students) -> matching.Narration:
    """One child: their pay code. Several: one reference, kept for this basket."""
    ids = sorted(s.pk for s in students)
    saved = request.session.get(NARRATION_KEY) or {}
    family_reference = saved.get("ref", "") if saved.get("ids") == ids else ""
    narration = matching.narration_for(students, family_reference=family_reference)
    if narration.kind == "reference":
        request.session[NARRATION_KEY] = {"ids": ids, "ref": narration.text}
    return narration


class PayView(ParentPage):
    template_name = "parents/pay.html"

    def _context(self, request, school, students, **extra):
        children = services.balances(students, with_components=True)
        cards = [_child_card(child) for child in children]
        together = sum((child.owed for child in children), ZERO)
        payer = request.session.get(PAYER_KEY) or {}
        return {
            "school": school,
            "cards": cards,
            "together": together,
            "family": len(children) > 1,
            "narration": _narration(request, students),
            "amount": extra.pop("amount", f"{together:.0f}" if together else ""),
            "payer_name": payer.get("name", ""),
            "payer_phone": payer.get("phone_typed", ""),
            "max_children": len(children) >= MAX_CHILDREN,
            **extra,
        }

    def get(self, request):
        school, students = basket(request)
        if not students:
            return redirect("parents:find_school")
        return self.render(request, self._context(request, school, students))

    def post(self, request):
        school, students = basket(request)
        if not students:
            return redirect("parents:find_school")
        action = request.POST.get("action", "pay")
        payer_name = request.POST.get("payer_name", "").strip()[:160]
        phone_typed = request.POST.get("payer_phone", "").strip()[:20]
        phone = signin.valid_phone(phone_typed) if phone_typed else ""
        request.session[PAYER_KEY] = {"name": payer_name, "phone": phone, "phone_typed": phone_typed}

        if action == "add":
            return redirect("parents:school", slug=school.slug)
        if action.startswith("remove:"):
            data = request.session.get(BASKET_KEY) or {}
            pk = action.split(":", 1)[1]
            data["ids"] = [i for i in data.get("ids", []) if str(i) != pk]
            request.session[BASKET_KEY] = data
            return redirect("parents:pay" if data["ids"] else "parents:find_school")

        def refuse(message, status=400):
            context = self._context(
                request, school, students, error=message, amount=request.POST.get("amount", ""),
            )
            return self.render(request, context, status=status)

        if not payer_name or not phone_typed:
            return refuse("Enter your name and phone number, for the receipt.")
        if not phone:
            return refuse("Enter a Nigerian phone number, like 0803 123 4567.")
        if not (signin.REPORT_PHONE.allow(phone) and signin.REPORT_CLIENT.allow(client_ip(request))):
            return refuse("Too many payments reported from here. Please try again later.", 429)

        slip = request.FILES.get("slip")
        if slip is not None:
            try:
                validate_receipt_upload(slip)
            except Exception as error:  # ValidationError: the message is for the payer
                return refuse(" ".join(getattr(error, "messages", [str(error)])))

        children = services.balances(students)
        together = sum((child.owed for child in children), ZERO)
        amount = parse_amount(request.POST.get("amount"))
        try:
            shares = services.plan_shares(school, children, amount, part=amount < together)
        except services.PayError as error:
            return refuse(str(error))
        narration = _narration(request, students)
        request.audit_actor_name = f"Pay code: {payer_name}"
        try:
            report = services.report_transfer(
                school=school, shares=shares, amount=amount, part=amount < together,
                payer_name=payer_name, payer_phone=phone, narration=narration.text,
                slip=slip, via_code=True,
                reference=narration.text if narration.kind == "reference" else "",
            )
        except services.PayError as error:
            return refuse(str(error))
        for key in (BASKET_KEY, NARRATION_KEY):
            request.session.pop(key, None)
        seen = request.session.get(RECEIPTS_KEY, [])
        request.session[RECEIPTS_KEY] = (seen + [report.reference])[-20:]
        return redirect("parents:receipt", reference=report.reference)


# ===========================================================================
# 5 The receipt
# ===========================================================================


def _joined(names) -> str:
    if len(names) <= 1:
        return names[0] if names else ""
    return ", ".join(names[:-1]) + " and " + names[-1]


def receipt_wording(*, status, names, amount, words, cleared, reason="") -> tuple[str, str]:
    """The receipt's title and line. Nothing reads as received until the school
    confirms it: a pending transfer says what will be true once it does.

    ``cleared``: once this money counts, nothing is left owing for these children.
    """
    who = _joined(names)
    if status == ParentPaymentStatus.VOID:
        if reason:
            return ("The school couldn't find this payment",
                    f"The school couldn't find this payment: {reason}. "
                    "Ask the school office about it, with the reference below.")
        return ("The school couldn't find this transfer",
                "Ask the school office about it, with the reference below.")
    if cleared:
        line = f"{who}'s {words['term'].lower()} fees for the {words['session']} session are paid."
    else:
        line = f"{naira(amount)} is recorded against {who}'s name."
    if status == ParentPaymentStatus.CONFIRMED:
        return ("Payment received" if cleared else "Part payment received"), line
    return "Transfer sent to the school", f"Once the school confirms it, {line}"


class ReceiptView(ParentPage):
    """What was reported, and its state. Pending until the school confirms it."""

    template_name = "parents/receipt.html"
    page_title = "Receipt"

    def get(self, request, reference):
        report = (
            ParentPayment.objects.filter(reference=reference).select_related("school").first()
        )
        if report is None or reference not in request.session.get(RECEIPTS_KEY, []):
            raise Http404("No such receipt.")
        payments = list(
            report.child_payments().select_related("student__school_class", "term")
            .order_by("student__last_name", "student__first_name")
        )
        children = {c.student.pk: c for c in services.balances(
            [p.student for p in payments], with_components=True,
        )}
        rows = []
        for payment in payments:
            child = children.get(payment.student_id)
            rows.append({
                "payment": payment,
                "child": child,
                "left": child.owed if child else ZERO,
                "lines": [line for line in services.fee_lines(child) if line.after > ZERO]
                if child else [],
            })
        status = report.status
        confirmed = status == ParentPaymentStatus.CONFIRMED
        term = payments[0].term if payments else None
        title, summary = receipt_wording(
            status=status, names=[p.student.full_name for p in payments],
            amount=report.amount, words=term_words(term),
            cleared=bool(rows) and all(row["left"] <= ZERO for row in rows),
            reason=next((p.void_reason for p in payments if p.void_reason), ""),
        )
        return self.render(request, {
            "whatsapp_url": _whatsapp_share(report, payments),
            "report": report, "rows": rows, "status": status, "title": title,
            "summary": summary, "confirmed": confirmed,
            "pending": status in {ParentPaymentStatus.PENDING, ParentPaymentStatus.PARTLY},
            "void": status == ParentPaymentStatus.VOID,
            "term": term, **term_words(term),
        })


def _whatsapp_share(report, payments) -> str:
    """A wa.me link that opens WhatsApp with the receipt's summary, for the payer to send.

    Nothing is sent by SchoolCord; the payer picks who gets it. First names only,
    as on the pay-code screens, and no link: the receipt page is the payer's own.
    """
    names = [p.student.first_name for p in payments]
    if len(names) > 1:
        who = ", ".join(names[:-1]) + " and " + names[-1]
    else:
        who = names[0] if names else ""
    lines = [
        f"SchoolCord receipt {report.reference}",
        f"{naira(report.amount)} to {report.school.name}" + (f" for {who}" if who else ""),
        f"Bank transfer, {report.created_at:%d %b %Y}",
        f"Status: {report.status_label}",
    ]
    return "https://wa.me/?text=" + quote("\n".join(lines))


