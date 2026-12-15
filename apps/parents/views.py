"""The parent app's screens, in the order a parent meets them.

1 Sign in (a code SchoolCord shows) → 2 Find your child's school → 3 Find your child →
4 Is this your child? (the last three digits of the number on file) → 5 Home →
6 Fees, in full or in part → 7 How to pay → 8 Transfer, then the receipt.

Anyone else paying uses a pay code and skips 1 to 5.

Every page here belongs to no member of staff, so ``public_preview`` keeps the
staff shell off even on a browser where somebody from the school is signed in.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View

from apps.core.branding import PRODUCT_NAME
from apps.core.ratelimit import DIRECTORY_ASK_CLIENT, DIRECTORY_ASK_PARENT, client_ip
from apps.directory import services as directory
from apps.directory.models import DirectoryInterest
from apps.payments.forms import validate_receipt_upload
from apps.schools.models import School
from apps.students.models import Student

from . import services, signin
from .models import ParentPayment, ParentPaymentStatus

ZERO = Decimal("0")
DRAFT_KEY = "parent_draft"
CANDIDATES_KEY = "parent_candidates"
CODE_STUDENT_KEY = "parent_code_student"
RECEIPTS_KEY = "parent_receipts"


def naira(amount) -> str:
    amount = Decimal(amount or 0)
    if amount == amount.to_integral_value():
        return f"₦{amount:,.0f}"
    return f"₦{amount:,.2f}"


def parse_amount(value) -> Decimal:
    cleaned = re.sub(r"[^\d.]", "", str(value or ""))
    try:
        amount = Decimal(cleaned) if cleaned else ZERO
    except InvalidOperation:
        return ZERO
    return amount.quantize(Decimal("0.01")) if amount > ZERO else ZERO


class ParentPage(View):
    """A parent screen. ``needs_parent`` sends a signed-out visitor to sign in."""

    needs_parent = True
    template_name = ""

    def dispatch(self, request, *args, **kwargs):
        request.parent = signin.current_parent(request)
        if request.parent is not None:
            # A phone number is not proof: an account's children show only on a
            # browser that passed the child check for it (see signin.device_trusted).
            request.parent.locked = not signin.device_trusted(request, request.parent)
            # Names the parent on the audit log, and so on the bursar's notification.
            request.audit_actor_name = f"Parent: {request.parent.name or request.parent.phone}"
        if self.needs_parent and request.parent is None:
            return redirect(f"{reverse('parents:signin')}?next={request.get_full_path()}")
        return super().dispatch(request, *args, **kwargs)

    def render(self, request, context=None, status=200):
        context = dict(context or {})
        context.setdefault("parent", request.parent)
        context["public_preview"] = True
        return render(request, self.template_name, context, status=status)


# ===========================================================================
# 1 Sign in
# ===========================================================================


class StartView(ParentPage):
    needs_parent = False

    def get(self, request):
        if request.parent is None:
            return redirect("parents:signin")
        if services.linked_students(request.parent):
            return redirect("parents:home")
        return redirect("parents:find_school")


class SignInView(ParentPage):
    needs_parent = False
    template_name = "parents/signin.html"

    def _next(self, request) -> str:
        target = request.POST.get("next") or request.GET.get("next") or ""
        if target and url_has_allowed_host_and_scheme(
            target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ) and target.startswith("/parents/"):
            return target
        return reverse("parents:start")

    def get(self, request):
        if request.parent is not None:
            return redirect(self._next(request))
        if request.GET.get("change"):
            request.session.pop("parent_pending_phone", None)
            request.session.pop("parent_shown_code", None)
        phone = request.session.get("parent_pending_phone", "")
        return self.render(request, {
            "step": 2 if phone else 1, "phone": phone,
            "shown_code": request.session.get("parent_shown_code", "") if phone else "",
            "phone_display": _display(phone), "next": self._next(request),
        })

    def post(self, request):
        next_url = self._next(request)
        if "code" in request.POST:
            phone = request.session.get("parent_pending_phone", "")
            if not phone:
                return redirect("parents:signin")
            try:
                parent = signin.check_code(phone, request.POST.get("code", ""))
            except signin.SignInError as error:
                return self.render(request, {
                    "step": 2, "phone": phone, "phone_display": _display(phone),
                    "shown_code": request.session.get("parent_shown_code", ""),
                    "error": str(error), "next": next_url,
                }, status=400)
            request.session.pop("parent_pending_phone", None)
            request.session.pop("parent_shown_code", None)
            signin.sign_in(request, parent)
            return redirect(next_url)

        phone = signin.valid_phone(request.POST.get("phone", ""))
        if not phone:
            return self.render(request, {
                "step": 1, "error": "Enter your mobile number, e.g. 0803 000 0000.",
                "typed": request.POST.get("phone", ""), "next": next_url,
            }, status=400)
        try:
            code = signin.send_code(request, phone)
        except signin.SignInError as error:
            return self.render(request, {
                "step": 1, "error": str(error), "typed": request.POST.get("phone", ""),
                "next": next_url,
            }, status=429)
        request.session["parent_pending_phone"] = phone
        # SchoolCord shows the code on the next screen; nothing is texted.
        request.session["parent_shown_code"] = code
        return redirect(f"{reverse('parents:signin')}?next={next_url}")


def _display(phone: str) -> str:
    from apps.students.validators import format_phone

    return format_phone(phone) if phone else ""


class SignOutView(ParentPage):
    needs_parent = False

    def post(self, request):
        signin.sign_out(request)
        messages.success(request, "Signed out.")
        return redirect("parents:signin")


# ===========================================================================
# 2-4 Find the school, find the child, confirm
# ===========================================================================


class FindSchoolView(ParentPage):
    template_name = "parents/find_school.html"

    def get(self, request):
        query = request.GET.get("q", "").strip()[:80]
        return self.render(request, {
            "query": query,
            # Payable: on SchoolCord, the parent app on, the bank account verified.
            "schools": services.schools_for_parents(query),
            # On SchoolCord, bank account not verified yet: found, not payable.
            "waiting_schools": services.schools_not_yet_paying(query),
            # Not on SchoolCord, shown with or without a search: never paid, no pay link.
            "directory_schools": directory.search(query),
            "has_children": bool(services.linked_students(request.parent)),
            # Children already on this account, but this browser hasn't proved one.
            "new_device": request.parent.locked and request.parent.active_links().exists(),
        })


class AskToJoinView(ParentPage):
    """A parent asks a directory school to join SchoolCord.

    Counted, nothing more: the row holds the school and the time, never who asked.
    """

    http_method_names = ["post"]

    def post(self, request, slug):
        entry = directory.unlinked_by_slug(slug)
        if entry is None:
            raise Http404("That school is not in the directory.")
        query = request.POST.get("q", "").strip()[:80]
        back = reverse("parents:find_school") + (f"?q={quote(query)}" if query else "")
        if not DIRECTORY_ASK_CLIENT.allow(client_ip(request)):
            messages.error(request, "Too many requests from here. Please try again later.")
            return redirect(back)
        # Hashed in the cache and forgotten after a day; never stored with the ask.
        if DIRECTORY_ASK_PARENT.allow(f"{request.parent.pk}:{entry.pk}"):
            DirectoryInterest.objects.create(school=entry)
        messages.success(request, f"Thank you. We'll let {entry.name} know parents want {PRODUCT_NAME}.")
        return redirect(back)


class FindChildView(ParentPage):
    template_name = "parents/find_child.html"

    def _school(self, slug) -> School:
        school = services.school_by_slug(slug)
        if school is None:
            raise Http404("That school is not taking payments here.")
        return school

    def get(self, request, slug):
        return self.render(request, {"school": self._school(slug)})

    def post(self, request, slug):
        school = self._school(slug)
        parent_name = request.POST.get("parent_name", "").strip()[:160]
        child_name = request.POST.get("child_name", "").strip()[:160]
        context = {"school": school, "parent_name": parent_name, "child_name": child_name}
        if not parent_name or len(child_name.split()) < 2:
            context["error"] = (
                "Enter your name, and your child's first name and surname."
            )
            return self.render(request, context, status=400)
        if not (signin.FIND_CLIENT.allow(client_ip(request))
                and signin.CHECK_PARENT.allow(f"find:{request.parent.pk}")):
            context["error"] = "Too many searches. Wait an hour and try again."
            return self.render(request, context, status=429)
        found = services.find_children(
            school, parent_name=parent_name, child_name=child_name
        )
        if not found:
            context["error"] = (
                "We couldn't find a match. Check the spelling is as the school has it, "
                "or ask the school for your child's pay code."
            )
            return self.render(request, context, status=404)
        if parent_name and not request.parent.name and not request.parent.locked:
            request.parent.name = parent_name
            request.parent.save(update_fields=["name", "updated_at"])
        request.session[CANDIDATES_KEY] = {
            "school": school.pk, "ids": [s.pk for s in found[:3]],
        }
        return redirect("parents:confirm", slug=school.slug)


class ConfirmChildView(ParentPage):
    template_name = "parents/confirm.html"

    def _candidates(self, request, slug):
        school = services.school_by_slug(slug)
        data = request.session.get(CANDIDATES_KEY) or {}
        if school is None or data.get("school") != school.pk:
            return school, []
        students = list(
            Student.all_objects.filter(pk__in=data.get("ids", []), school=school)
            .select_related("school_class")
        )
        return school, students

    def get(self, request, slug):
        school, students = self._candidates(request, slug)
        if not students:
            return redirect("parents:find_school")
        return self.render(request, {"school": school, "students": students})

    def post(self, request, slug):
        school, students = self._candidates(request, slug)
        if not students:
            return redirect("parents:find_school")
        typed = "".join(request.POST.getlist("digit")) or request.POST.get("digits", "")
        typed = re.sub(r"\D", "", typed)
        context = {"school": school, "students": students}
        keys = [f"child:{s.pk}" for s in students]
        if any(signin.CHECK_CHILD.is_exhausted(k) for k in keys) or not signin.CHECK_PARENT.allow(
            f"verify:{request.parent.pk}"
        ):
            context["error"] = (
                "Too many tries. For your child's safety, wait an hour or ask the "
                "school for your pay code."
            )
            return self.render(request, context, status=429)
        matched = [s for s in students if services.digits_match(s, typed)]
        if not matched:
            for key in keys:
                signin.CHECK_CHILD.hit(key)
            context["error"] = "Those digits don't match the number the school has."
            return self.render(request, context, status=400)
        for student in matched:
            how = "phone" if services.phone_on_file(student, request.parent.phone) else "digits"
            services.link(request.parent, student, how)
            number = services.matched_number(student, typed)
            for sibling in services.siblings_for(student, number):
                services.link(request.parent, sibling, "sibling")
        request.session.pop(CANDIDATES_KEY, None)
        was_locked = request.parent.locked
        request.parent.locked = False
        shown = len(services.linked_students(request.parent))
        messages.success(
            request,
            "Confirmed. " + ("Your children are below." if shown > 1 else "Your child is below."),
        )
        response = redirect("parents:home")
        if was_locked:
            # This browser proved a child of this account: from now on it may see them.
            signin.trust_device(response, request.parent)
        return response


# ===========================================================================
# 5 Home
# ===========================================================================


class HomeView(ParentPage):
    template_name = "parents/home.html"

    def get(self, request):
        students = services.linked_students(request.parent)
        if not students:
            return redirect("parents:find_school")
        children = services.balances(students)
        groups: dict[int, dict] = {}
        for child in children:
            school = child.student.school
            group = groups.setdefault(school.pk, {"school": school, "children": []})
            group["children"].append(child)
        for group in groups.values():
            kids = group["children"]
            group["owed"] = sum((c.owed for c in kids), ZERO)
            group["pending"] = sum((c.pending for c in kids), ZERO)
            group["term"] = next((c.term for c in kids if c.term), None)
            dues = [c.term.due_date for c in kids if c.term and c.term.due_date and c.owed]
            group["due"] = min(dues) if dues else None
        reports = list(
            ParentPayment.objects.filter(parent=request.parent).select_related("school")[:5]
        )
        for report in reports:
            report.children = [
                p.student for p in report.child_payments().select_related("student")
            ]
        return self.render(request, {
            "groups": list(groups.values()),
            "child_count": len(children),
            "reports": reports,
        })


# ===========================================================================
# 6 Fees: in full or in part
# ===========================================================================


def _owed_lines(child) -> list[dict]:
    """The full-payment breakdown, adding up to what the child owes."""
    position = child.position
    lines = [(c.name, c.amount) for c in child.components]
    if position.adjustment:
        lines.append(("Discount" if position.adjustment < 0 else "Extra charges",
                      position.adjustment))
    if position.arrears_outstanding:
        lines.append(("Owed from earlier terms", position.arrears_outstanding))
    if child.paid_this_term:
        lines.append(("Paid this term", -child.paid_this_term))
    if child.pending:
        lines.append(("Waiting for the school to check", -child.pending))
    return [{"name": name, "amount": abs(amount), "minus": amount < 0}
            for name, amount in lines if amount]


class FeesView(ParentPage):
    """Pay for one child, or several at one school, in full or in part."""

    template_name = "parents/fees.html"

    def _children(self, request, slug):
        school = services.school_by_slug(slug)
        if school is None:
            raise Http404("That school is not taking payments here.")
        students = [s for s in services.linked_students(request.parent) if s.school_id == school.pk]
        if not students:
            raise Http404("No children of yours at that school.")
        return school, services.balances(students, with_components=len(students) == 1)

    def get(self, request, slug):
        school, children = self._children(request, slug)
        return self.render(request, self._context(school, children, request.GET))

    def _context(self, school, children, data, error=""):
        mode = data.get("mode", "full")
        ticked = set(data.getlist("child")) if hasattr(data, "getlist") and data.getlist("child") else {
            str(c.student.pk) for c in children if c.owed > ZERO
        }
        rows = [{"child": c, "ticked": str(c.student.pk) in ticked} for c in children]
        together = sum((c.owed for c in children), ZERO)
        context = {
            "school": school,
            "children": children,
            "rows": rows,
            "one": children[0] if len(children) == 1 else None,
            "mode": "part" if mode == "part" else "full",
            "amount": data.get("amount", ""),
            "together": together,
            "error": error,
        }
        if len(children) == 1:
            context["lines"] = _owed_lines(children[0])
        return context

    def post(self, request, slug):
        school, children = self._children(request, slug)
        part = request.POST.get("mode") == "part"
        if len(children) == 1:
            chosen = children
        elif part:
            chosen = [c for c in children if c.owed > ZERO]
        else:
            ticked = set(request.POST.getlist("child"))
            chosen = [c for c in children if str(c.student.pk) in ticked]
        amount = parse_amount(request.POST.get("amount")) if part else sum(
            (c.owed for c in chosen), ZERO
        )
        try:
            shares = services.plan_shares(school, chosen, amount, part=part)
        except services.PayError as error:
            return self.render(
                request, self._context(school, children, request.POST, str(error)), status=400
            )
        _save_draft(request, school, shares, amount, part, via_code=False)
        return redirect("parents:method")


def _save_draft(request, school, shares, amount, part, *, via_code):
    request.session[DRAFT_KEY] = {
        "school": school.pk,
        "shares": {str(pk): str(share) for pk, share in shares.items()},
        "amount": str(amount),
        "part": bool(part),
        "via_code": bool(via_code),
    }


# ===========================================================================
# 7 How to pay, then the transfer
# ===========================================================================


class DraftMixin:
    def draft(self, request):
        data = request.session.get(DRAFT_KEY)
        if not data:
            return None
        school = School.all_objects.filter(pk=data["school"]).first()
        if school is None or not services.school_takes_parents(school):
            return None
        shares = {int(pk): Decimal(v) for pk, v in data["shares"].items()}
        students = {
            s.pk: s for s in Student.all_objects.filter(pk__in=list(shares), school=school)
            .select_related("school_class")
        }
        if data.get("via_code"):
            if request.session.get(CODE_STUDENT_KEY) not in shares:
                return None
        else:
            if request.parent is None:
                return None
            mine = {s.pk for s in services.linked_students(request.parent)}
            if not set(shares) <= mine:
                return None
        return {
            "school": school,
            "shares": shares,
            "students": [students[pk] for pk in shares if pk in students],
            "amount": Decimal(data["amount"]),
            "part": data["part"],
            "via_code": data.get("via_code", False),
        }

    def summary(self, draft) -> str:
        students = draft["students"]
        if len(students) == 1:
            name = students[0].first_name
            return f"Part payment for {name}" if draft["part"] else f"{name}'s fees"
        return (f"Part payment for {len(students)} children" if draft["part"]
                else f"Fees for {len(students)} children")


class MethodView(DraftMixin, ParentPage):
    needs_parent = False
    template_name = "parents/method.html"

    def get(self, request):
        draft = self.draft(request)
        if draft is None:
            return redirect("parents:start")
        return self.render(request, {
            "draft": draft, "summary": self.summary(draft),
            "back": _back_for(draft),
        })

    def post(self, request):
        draft = self.draft(request)
        if draft is None:
            return redirect("parents:start")
        if request.POST.get("method") != "transfer" or not draft["school"].has_bank_account:
            messages.error(request, "Choose a way to pay that is open.")
            return redirect("parents:method")
        return redirect("parents:transfer")


def _back_for(draft) -> str:
    if draft["via_code"]:
        return reverse("parents:paycode")
    return reverse("parents:fees", args=[draft["school"].slug])


class TransferView(DraftMixin, ParentPage):
    needs_parent = False
    template_name = "parents/transfer.html"

    def _context(self, request, draft, **extra):
        students = draft["students"]
        if len(students) == 1:
            narration = services.pay_code_for(students[0])
        else:
            narration = request.session.get("parent_narration") or services.new_reference()
            request.session["parent_narration"] = narration
        return {
            "draft": draft, "summary": self.summary(draft), "narration": narration,
            "today": timezone.localdate(), **extra,
        }

    def get(self, request):
        draft = self.draft(request)
        if draft is None or not draft["school"].has_bank_account:
            return redirect("parents:start")
        return self.render(request, self._context(request, draft))

    def post(self, request):
        draft = self.draft(request)
        if draft is None or not draft["school"].has_bank_account:
            return redirect("parents:start")
        context = self._context(request, draft)
        payer_name = request.POST.get("payer_name", "").strip()[:160]
        payer_phone = request.POST.get("payer_phone", "").strip()
        if draft["via_code"] and not payer_name:
            context["error"] = "Enter your name, so the school knows who paid."
            return self.render(request, context, status=400)
        slip = request.FILES.get("slip")
        if slip is not None:
            try:
                validate_receipt_upload(slip)
            except Exception as error:  # ValidationError: the message is for the payer
                context["error"] = " ".join(getattr(error, "messages", [str(error)]))
                return self.render(request, context, status=400)
        date_paid = _date_or_today(request.POST.get("date_paid"))
        if date_paid is None:
            context["error"] = "That date is in the future."
            return self.render(request, context, status=400)
        parent = request.parent if not draft["via_code"] else None
        if parent is None:
            request.audit_actor_name = f"Pay code: {payer_name}"
        if parent is not None and not payer_name:
            payer_name = parent.name
        if parent is not None and not payer_phone:
            payer_phone = parent.phone
        try:
            report = services.report_transfer(
                school=draft["school"], shares=draft["shares"], amount=draft["amount"],
                part=draft["part"], parent=parent, payer_name=payer_name,
                payer_phone=payer_phone, date_paid=date_paid,
                narration=context["narration"], slip=slip, via_code=draft["via_code"],
                # Several children: the code typed in the narration is the payment's own.
                reference=context["narration"] if len(draft["students"]) > 1 else "",
            )
        except services.PayError as error:
            context["error"] = str(error)
            return self.render(request, context, status=400)
        request.session.pop(DRAFT_KEY, None)
        request.session.pop("parent_narration", None)
        seen = request.session.get(RECEIPTS_KEY, [])
        request.session[RECEIPTS_KEY] = (seen + [report.reference])[-20:]
        return redirect("parents:receipt", reference=report.reference)


def _date_or_today(value):
    from datetime import date

    if not value:
        return timezone.localdate()
    try:
        chosen = date.fromisoformat(value)
    except ValueError:
        return timezone.localdate()
    return None if chosen > timezone.localdate() else chosen


# ===========================================================================
# 8 The receipt
# ===========================================================================


class ReceiptView(ParentPage):
    needs_parent = False
    template_name = "parents/receipt.html"

    def get(self, request, reference):
        report = (
            ParentPayment.objects.filter(reference=reference)
            .select_related("school").first()
        )
        allowed = report is not None and (
            (request.parent is not None and not request.parent.locked
             and report.parent_id == request.parent.pk)
            or reference in request.session.get(RECEIPTS_KEY, [])
        )
        if not allowed:
            raise Http404("No such receipt.")
        payments = list(
            report.child_payments().select_related("student__school_class", "term")
            .order_by("student__last_name", "student__first_name")
        )
        children = services.balances([p.student for p in payments])
        left = {c.student.pk: c for c in children}
        rows = [{"payment": p, "balance": left.get(p.student_id)} for p in payments]
        status = report.status
        return self.render(request, {
            "whatsapp_url": _whatsapp_share(report, payments),
            "report": report, "rows": rows, "status": status,
            "confirmed": status == ParentPaymentStatus.CONFIRMED,
            "pending": status in {ParentPaymentStatus.PENDING, ParentPaymentStatus.PARTLY},
            "void": status == ParentPaymentStatus.VOID,
            "term": payments[0].term if payments else None,
            "home": reverse("parents:home") if request.parent else reverse("parents:paycode"),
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


# ===========================================================================
# A Pay with a code: anyone, no sign-in
# ===========================================================================


class PayCodeView(ParentPage):
    needs_parent = False
    template_name = "parents/paycode.html"

    def get(self, request):
        if request.GET.get("reset"):
            request.session.pop(CODE_STUDENT_KEY, None)
        pk = request.session.get(CODE_STUDENT_KEY)
        student = Student.all_objects.filter(pk=pk).select_related(
            "school_class", "school"
        ).first() if pk else None
        if student is not None and not services.school_takes_parents(student.school):
            student = None
        context = {}
        if student is not None:
            context["child"] = services.balances([student])[0]
        return self.render(request, context)

    def post(self, request):
        if "continue" in request.POST:
            pk = request.session.get(CODE_STUDENT_KEY)
            student = Student.all_objects.filter(pk=pk).select_related("school").first()
            if student is None or not services.school_takes_parents(student.school):
                return redirect("parents:paycode")
            child = services.balances([student])[0]
            amount = parse_amount(request.POST.get("amount")) or child.owed
            if amount <= ZERO:
                return self.render(request, {
                    "child": child, "error": "Enter an amount to pay.",
                }, status=400)
            _save_draft(
                request, student.school, {student.pk: amount}, amount,
                amount < child.owed, via_code=True,
            )
            return redirect("parents:method")

        code = request.POST.get("code", "")
        if not signin.PAYCODE_CLIENT.allow(client_ip(request)):
            return self.render(request, {
                "error": "Too many codes tried. Wait an hour and try again.", "typed": code,
            }, status=429)
        student = services.code_owner(code)
        if student is None:
            return self.render(request, {
                "error": "We don't recognise that code. Check it against the fee slip.",
                "typed": code,
            }, status=404)
        if not services.school_takes_parents(student.school):
            # A real code: say whose, and why it cannot be paid yet, rather than
            # "not recognised", which sends the family back to a correct slip.
            return self.render(request, {
                "error": (
                    f"This code is for {student.school.name}. They are not taking payments "
                    f"through {PRODUCT_NAME} yet: they need to confirm their bank account. "
                    "Please pay the school directly for now, or try again later."
                ),
                "typed": code,
            }, status=409)
        request.session[CODE_STUDENT_KEY] = student.pk
        return redirect("parents:paycode")
