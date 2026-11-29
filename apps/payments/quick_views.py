"""Quick payment: one child, one amount, one tap, then the next parent.

The bursary window at the start of term is a queue. The full record form asks for
everything a payment can carry; this screen asks for the three things almost every
payment is -- who, how much, and how it was paid -- and pre-fills the amount with
what the child still owes, because that is what most parents have come to pay.

It saves through :class:`~apps.payments.forms.QuickPaymentForm`, a narrowed
``PaymentForm``, and the same duplicate guard as the full form, so nothing about
how money is recorded, termed or confirmed differs between the two. A payment that
needs a slip, a reference, another date or a pending check goes to the full form.

Works without scripting: the search is a GET of this page, a result is a link that
selects the child, and saving is an ordinary POST. The script only makes the same
steps happen without a page load.
"""

from __future__ import annotations

import datetime
import json
from decimal import Decimal

from django.contrib import messages as flash
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseRedirect, JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.views.generic import CreateView, FormView, View

from apps.core.permissions import Capability, has_capability
from apps.core.templatetags.money import naira
from apps.families.models import Family
from apps.students import fees
from apps.students.models import Student, StudentStatus

from . import allocation, duplicates, quick_family
from .forms import SEARCH_MIN_LENGTH, QuickPaymentForm, matching_students
from .models import Payment, PaymentLabel, PaymentStatus, PaymentTransaction, TransactionKind
from .views import RecordPaymentsMixin, TermMixin

#: Results in one quick search. A phone screen shows about this many.
QUICK_SEARCH_LIMIT = 8
#: How many recently paid-for children the screen offers to tap.
RECENT_COUNT = 3


def _start_of_today() -> datetime.datetime:
    today = timezone.localdate()
    return timezone.make_aware(datetime.datetime.combine(today, datetime.time.min))


def _sees_several_campuses() -> bool:
    return Student.objects.values("branch").distinct().count() > 1


def student_card(student: Student, position, *, with_campus: bool) -> dict:
    """What the screen shows for one child, and what the script needs to fill in.

    The admission number is always shown beside the class: two children can share
    a name, and the number is what is printed on the parent's slip.
    """
    owed = position.total_owed if position is not None else Decimal("0")
    detail = f"{student.school_class.display_name} · {student.admission_number}"
    if with_campus:
        detail = f"{detail} · {student.branch.name}"
    return {
        "id": student.pk,
        "name": student.full_name,
        "first_name": student.first_name,
        "initials": student.initials,
        "detail": detail,
        "owed": owed,
        "owed_text": naira(owed) if owed > 0 else "Paid up",
        "paid_up": owed <= 0,
        "priced": bool(position and position.is_priced),
    }


def cards_for(students, *, with_campus: bool | None = None) -> list[dict]:
    """Cards for several children, with their balances read in one pass."""
    students = list(students)
    if not students:
        return []
    if with_campus is None:
        with_campus = _sees_several_campuses()
    schedule = fees.load(students)
    return [
        student_card(s, schedule.position_for(s), with_campus=with_campus)
        for s in students
    ]


def search_cards(query: str) -> list[dict]:
    query = (query or "").strip()
    if len(query) < SEARCH_MIN_LENGTH:
        return []
    students = matching_students(query).order_by("first_name", "last_name", "pk")
    return cards_for(students[:QUICK_SEARCH_LIMIT])


def _can_take_family_payments(request) -> bool:
    """The Family tab: only where the school has families and this role may see them."""
    return has_capability(request.user, Capability.VIEW_FAMILIES)


def _grouped(amount: Decimal) -> str:
    """45000 as "45,000", the way the amount box shows it."""
    return f"{amount:,.0f}" if amount == amount.to_integral_value() else f"{amount:,.2f}"


def _with_json(cards: list[dict]) -> list[dict]:
    """Each family card with itself as JSON, for the row's data attribute."""
    return [{**card, "json": json.dumps(quick_family.json_card(card))} for card in cards]


class QuickScreenMixin(RecordPaymentsMixin, TermMixin):
    """What both tabs share: the header's count, the term, and which tabs exist."""

    template_name = "payments/quick.html"
    mode = "single"

    def recorded_today(self):
        """Children's payments this person recorded today. A family payment counts
        once per child it reached, as each is a payment on that child's ledger."""
        return (
            Payment.objects.filter(
                recorded_by=self.request.user, created_at__gte=_start_of_today()
            )
            .exclude(status=PaymentStatus.VOID)
        )

    def screen_context(self) -> dict:
        return {
            "page_title": "Record payment",
            "mode": self.mode,
            "can_family": _can_take_family_payments(self.request),
            "term": self.current_term(),
            "count_today": self.recorded_today().count(),
            "min_length": SEARCH_MIN_LENGTH,
        }


class QuickPaymentView(QuickScreenMixin, CreateView):
    """The One student tab. GET shows it; POST records and comes back."""

    model = Payment
    form_class = QuickPaymentForm

    # ----- What the screen is showing --------------------------------------

    def recent_students(self) -> list[Student]:
        seen, recent = set(), []
        rows = (
            self.recorded_today()
            .filter(student__status=StudentStatus.ACTIVE)
            .select_related("student__school_class", "student__branch")
            .order_by("-created_at", "-pk")[:30]
        )
        for payment in rows:
            if payment.student_id not in seen:
                seen.add(payment.student_id)
                recent.append(payment.student)
            if len(recent) == RECENT_COUNT:
                break
        return recent

    def selected_student(self, form) -> Student | None:
        """Whoever is chosen: the form's own choice on a POST, else ``?student=``."""
        queryset = form.fields["student"].queryset
        raw = form["student"].value() if form.is_bound else self.request.GET.get("student")
        try:
            return queryset.filter(pk=int(raw)).first() if raw else None
        except (TypeError, ValueError):
            return None

    def just_recorded(self) -> Payment | None:
        done = self.request.GET.get("done", "")
        if not done.isdigit():
            return None
        return (
            Payment.objects.filter(pk=int(done), recorded_by=self.request.user)
            .exclude(status=PaymentStatus.VOID)
            .select_related("student")
            .first()
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        form = context["form"]
        with_campus = _sees_several_campuses()

        selected = self.selected_student(form)
        selected_card = None
        if selected is not None:
            selected_card = cards_for([selected], with_campus=with_campus)[0]

        query = "" if selected else self.request.GET.get("q", "").strip()

        amount = form["amount"].value() if form.is_bound else None
        if amount is None and selected_card and not selected_card["paid_up"]:
            owed = selected_card["owed"]
            amount = _grouped(owed)

        done = self.just_recorded()
        done_owed = None
        if done is not None:
            done_owed = fees.position_for(done.student).total_owed

        context.update(self.screen_context())
        context.update(
            query=query,
            results=search_cards(query) if query else [],
            searched=len(query) >= SEARCH_MIN_LENGTH,
            recent=cards_for(self.recent_students(), with_campus=with_campus),
            selected=selected_card,
            amount_value=amount or "",
            method_value=(form["method"].value() or "transfer"),
            done=done,
            done_owed=done_owed,
            search_url=reverse("payments:quick_search"),
        )
        return context

    # ----- Recording ---------------------------------------------------------

    def form_valid(self, form):
        cleaned = form.cleaned_data
        student = cleaned["student"]
        with transaction.atomic():
            duplicates.lock_row(Student, student.pk)
            twin = duplicates.recent_twin(
                Payment.all_objects.filter(
                    student=student,
                    amount=cleaned["amount"],
                    date_paid=timezone.localdate(),
                    label=PaymentLabel.SCHOOL_FEES,
                    method=cleaned["method"],
                    reference="",
                ),
                recorded_by=self.request.user,
            )
            if twin is None:
                self.object = form.save(user=self.request.user)
        if twin is not None:
            self.object = twin
            flash.info(
                self.request,
                f"{naira(twin.amount)} for {twin.student.full_name} was already "
                f"recorded a moment ago, so it was not added again.",
            )
        return HttpResponseRedirect(self.get_success_url())

    def get_success_url(self):
        return f"{reverse('payments:quick')}?done={self.object.pk}"


class QuickStudentSearchView(RecordPaymentsMixin, View):
    """The quick screen's live search: matching children and what each owes, as JSON.

    Tenant-scoped through ``matching_students``. Amounts travel as strings so no
    kobo is lost to a float on the way.
    """

    def get(self, request):
        results = [
            {**card, "owed": str(card["owed"])}
            for card in search_cards(request.GET.get("q", ""))
        ]
        return JsonResponse({"results": results})


# ===========================================================================
# The Family tab
# ===========================================================================


class FamilyTabMixin:
    """Refused outright where the school has no families or the role can't see them."""

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not _can_take_family_payments(request):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


class QuickFamilyView(FamilyTabMixin, QuickScreenMixin, FormView):
    """One sum from a parent, shared between their children, then the next parent.

    Saved by :class:`~apps.payments.quick_family.QuickFamilyForm`, which receives and
    shares through :mod:`apps.payments.allocation` in one transaction.
    """

    form_class = quick_family.QuickFamilyForm
    mode = "family"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        requested = self.request.GET.get("family", "")
        if self.request.method == "GET" and requested.isdigit():
            family = quick_family.visible_families().filter(pk=int(requested)).first()
            if family is not None:
                kwargs["initial"] = {**kwargs.get("initial", {}), "family": family}
        return kwargs

    def recent_families(self) -> list[Family]:
        seen, recent = set(), []
        rows = (
            PaymentTransaction.objects.filter(
                kind=TransactionKind.FAMILY, recorded_by=self.request.user,
                created_at__gte=_start_of_today(),
            )
            .exclude(status=PaymentStatus.VOID)
            .select_related("family")
            .order_by("-created_at", "-pk")[:30]
        )
        visible = set(quick_family.visible_families().values_list("pk", flat=True))
        for txn in rows:
            if txn.family_id in visible and txn.family_id not in seen:
                seen.add(txn.family_id)
                recent.append(txn.family)
            if len(recent) == RECENT_COUNT:
                break
        return recent

    def just_recorded(self) -> PaymentTransaction | None:
        done = self.request.GET.get("done", "")
        if not done.isdigit():
            return None
        return (
            PaymentTransaction.objects.filter(
                pk=int(done), kind=TransactionKind.FAMILY, recorded_by=self.request.user
            )
            .exclude(status=PaymentStatus.VOID)
            .select_related("family")
            .first()
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        form = context["form"]
        context.update(self.screen_context())

        card = None
        family = form.family_chosen()
        if family is not None:
            card = quick_family.family_card(family, form.summary)
            suggested = quick_family.suggested_split(card["owed"], form.children)
            for child in card["children"]:
                name = form.share_name_for_id(child["id"])
                if form.is_bound:
                    child["value"] = form.data.get(name, "")
                else:
                    share = suggested.get(child["id"])
                    child["value"] = _grouped(share) if share else ""
                child["field"] = name
                child["errors"] = [str(e) for e in form.errors.get(name, [])]
        query = "" if card else self.request.GET.get("q", "").strip()

        total = form["total"].value() if form.is_bound else None
        if total is None and card is not None and not card["paid_up"]:
            total = _grouped(card["owed"])

        done = self.just_recorded()
        context.update(
            query=query,
            family_results=_with_json(quick_family.search_families(query) if query else []),
            searched=len(query) >= SEARCH_MIN_LENGTH,
            recent_families=_with_json(
                [quick_family.family_card(f) for f in self.recent_families()]
            ),
            family=card,
            family_json=json.dumps(quick_family.json_card(card)) if card else "",
            total_value=total or "",
            method_value=(form["method"].value() or "transfer"),
            done_family=done,
            done_children=(
                done.shares().exclude(status=PaymentStatus.VOID).count() if done else 0
            ),
            search_url=reverse("payments:quick_family_search"),
        )
        return context

    def form_valid(self, form):
        try:
            txn, repeated = form.save(actor=self.request.user)
        except allocation.AllocationError as refused:
            form.add_error(None, f"{refused.student.full_name}: {refused}")
            return self.form_invalid(form)
        if repeated:
            flash.info(
                self.request,
                f"{naira(txn.amount)} from {txn.family.name} was already recorded a "
                f"moment ago, so it was not added again.",
            )
        return HttpResponseRedirect(f"{reverse('payments:quick_family')}?done={txn.pk}")


class QuickFamilySearchView(FamilyTabMixin, RecordPaymentsMixin, View):
    """The Family tab's live search, as JSON. Scoped like the screen itself."""

    def get(self, request):
        results = [
            quick_family.json_card(card)
            for card in quick_family.search_families(request.GET.get("q", ""))
        ]
        return JsonResponse({"results": results})
