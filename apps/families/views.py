"""Family screens. Nothing filters by school: the scoped managers already have."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.generic import CreateView, DetailView, ListView, UpdateView, View

from apps.core.permissions import Capability, CapabilityRequiredMixin, has_capability
from apps.core.templatetags.money import naira
from apps.payments import shared
from apps.payments.models import PaymentStatus

from .balances import summary_for
from .forms import AddChildForm, FamilyDetailsForm, FamilyForm
from .models import Family, FamilyMembership
from . import search, suggestions
from .services import FamilyLinkError, link, unlink

ZERO = Decimal("0")


class ViewFamiliesMixin(CapabilityRequiredMixin):
    capability = Capability.VIEW_FAMILIES


class ManageFamiliesMixin(CapabilityRequiredMixin):
    capability = Capability.MANAGE_FAMILIES


class FamilyListView(ViewFamiliesMixin, ListView):
    model = Family
    template_name = "families/family_list.html"
    context_object_name = "families"
    paginate_by = 25

    def get_queryset(self):
        families = (
            super()
            .get_queryset()
            .annotate(
                child_count=Count("memberships", filter=Q(memberships__ended_at__isnull=True))
            )
        )
        query = self.request.GET.get("q", "").strip()
        if query:
            families = families.filter(
                Q(name__icontains=query)
                | Q(family_code__icontains=query)
                | Q(contact_name__icontains=query)
                | Q(contact_phone__icontains=query)
            )
        return families

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["query"] = self.request.GET.get("q", "").strip()
        # What each family on this page owes, for the phone's cards: one batch.
        from .balances import owed_by_family

        balances = owed_by_family(context["families"])
        context["family_cards"] = [balances[family.pk] for family in context["families"]]
        context["first_owing"] = next(
            (card.family.pk for card in context["family_cards"] if card.total_owed), None
        )
        context["page_title"] = "Families"
        return context


class FamilyDetailView(ViewFamiliesMixin, DetailView):
    model = Family
    template_name = "families/family_detail.html"
    context_object_name = "family"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["summary"] = summary_for(self.object)
        context["add_form"] = AddChildForm()
        context["show_campus"] = _shows_campus(self.request.user)
        summary = context["summary"]
        context["paid_total"] = sum((row.position.paid for row in summary.children), ZERO)
        context["expected_total"] = sum(
            (row.position.expected for row in summary.children), ZERO
        )
        context["can_record_payments"] = has_capability(
            self.request.user, Capability.RECORD_PAYMENTS
        )
        if has_capability(self.request.user, Capability.VIEW_PAYMENTS):
            context["payments"] = shared.transactions().filter(family=self.object).order_by(
                "-date_paid", "-id"
            )[:HISTORY_LIMIT]
            context["history"] = _history(
                context["payments"], [row.student.pk for row in summary.children]
            )
        context["page_title"] = self.object.name
        return context


#: How many payments the family profile lists before "See all".
HISTORY_LIMIT = 10


@dataclass(frozen=True)
class HistoryRow:
    """One line of the family's payment history: a family payment or one child's."""

    url: str
    title: str
    meta: str
    date_paid: object
    amount: Decimal
    status: str
    status_label: str
    sort_key: tuple


def _history(family_payments, child_ids) -> list[HistoryRow]:
    """The family's payments and its children's own payments, newest first.

    A share of a family payment is not listed again under the child: the family
    payment it came from is already a row.
    """
    from apps.payments.models import Payment, TransactionKind

    rows = []
    for txn in family_payments:
        if txn.status == PaymentStatus.VOID:
            note = "Voided"
        elif txn.left:
            note = f"{naira(txn.left)} not yet allocated"
        else:
            note = "Fully shared"
        rows.append(HistoryRow(
            url=txn.get_absolute_url(), title=f"Family payment \u00b7 {txn.number}",
            meta=note, date_paid=txn.date_paid, amount=txn.amount, status=txn.status,
            status_label=_status_label(txn.status, txn.get_status_display()),
            sort_key=(txn.date_paid, 1, txn.pk),
        ))
    own = (
        Payment.objects.filter(student_id__in=child_ids)
        .exclude(transaction__kind=TransactionKind.FAMILY)
        .select_related("student")
        .order_by("-date_paid", "-id")[:HISTORY_LIMIT]
    )
    for payment in own:
        rows.append(HistoryRow(
            url=payment.get_absolute_url(),
            title=f"{payment.student.first_name} \u00b7 Receipt {payment.receipt_number}",
            meta=payment.get_method_display(), date_paid=payment.date_paid,
            amount=payment.amount, status=payment.status,
            status_label=payment.status_label,
            sort_key=(payment.date_paid, 0, payment.pk),
        ))
    rows.sort(key=lambda row: row.sort_key, reverse=True)
    return rows[:HISTORY_LIMIT]


def _status_label(status: str, display: str) -> str:
    return "Pending check" if status == PaymentStatus.PENDING else display


def _shows_campus(user) -> bool:
    """Campus names help the owner, who sees every campus; a principal sees one."""
    from apps.core.roles import Scope, scope_for

    return scope_for(user.role) is not Scope.BRANCH


class StudentSearchView(ManageFamiliesMixin, View):
    """Children matching what has been typed, as JSON, for the family screens."""

    def get(self, request):
        show_campus = _shows_campus(request.user)
        return JsonResponse({"results": [
            found.as_json(show_campus=show_campus)
            for found in search.find(request.GET.get("q", ""))
        ]})


class FamilyCreateView(ManageFamiliesMixin, View):
    """A new family, starting from its children.

    Search for each sibling by name or admission number, add them, check the
    details (filled in from the first child), then create. The family and every
    link are made in one transaction, through ``services.link``, so a child
    already in a family stops the whole thing and nothing is half-made.

    Works without JavaScript: searching and adding are GET requests that carry
    the children chosen so far (``child``) along. js/family-builder.js does the
    same in place, as the person types.
    """

    template_name = "families/family_create.html"

    def _school(self):
        school = self.request.user.school
        if school is None:
            # A platform account belongs to no school, so there is nowhere to put it.
            raise Http404("Families are created from inside a school.")
        return school

    def _chosen_ids(self, data) -> list[str]:
        ids = [value for value in data.getlist("child") if value != data.get("remove")]
        if data.get("add"):
            ids.append(data["add"])
        return ids

    def _page(self, request, chosen, form, query="", status=200):
        chosen_ids = {found.student.pk for found in chosen}
        results = [f for f in search.find(query) if f.student.pk not in chosen_ids]
        return render(request, self.template_name, {
            "page_title": "New family",
            "form": form,
            "chosen": chosen,
            "query": query,
            "results": results,
            "searched": len(query.strip()) >= search.MIN_LENGTH,
            "min_length": search.MIN_LENGTH,
            "show_campus": _shows_campus(request.user),
        }, status=status)

    def get(self, request):
        self._school()
        chosen = search.chosen(self._chosen_ids(request.GET))
        initial = {}
        if chosen:
            first = chosen[0].student
            initial = {
                "name": f"The {first.last_name} family",
                "contact_name": first.parent_name,
                "contact_phone": first.parent_phone,
                "contact_email": first.parent_email,
            }
        form = FamilyDetailsForm(school=self._school(), initial=initial)
        return self._page(request, chosen, form, request.GET.get("q", ""))

    def post(self, request):
        school = self._school()
        chosen = search.chosen(request.POST.getlist("child"))
        form = FamilyDetailsForm(request.POST, school=school)
        if not chosen:
            form.add_error(None, "Add at least one child to the family.")
        taken = [f for f in chosen if f.family is not None]
        for found in taken:
            form.add_error(
                None,
                f"{found.student.full_name} is already in {found.family.name}. "
                f"Remove them from that family first.",
            )
        if not form.is_valid():
            return self._page(request, chosen, form, status=200)
        try:
            with transaction.atomic():
                family = form.save()
                for found in chosen:
                    link(family, found.student, by=request.user)
        except FamilyLinkError as refused:
            form.add_error(None, str(refused))
            return self._page(request, search.chosen(request.POST.getlist("child")), form)
        count = len(chosen)
        messages.success(
            request, f"{family.name} created with {count} child{'' if count == 1 else 'ren'}."
        )
        return HttpResponseRedirect(family.get_absolute_url())


class FamilyUpdateView(ManageFamiliesMixin, UpdateView):
    model = Family
    form_class = FamilyForm
    template_name = "families/family_form.html"
    extra_context = {"page_title": "Edit family", "verb": "Save"}


class FamilySuggestionsView(ManageFamiliesMixin, View):
    """Children who share a phone or email. Only ever a question; staff decide."""

    def get(self, request):
        return render(request, "families/suggestions.html", {
            "groups": suggestions.groups(),
            "page_title": "Suggested families",
        })

    def post(self, request):
        signature = request.POST.get("signature", "")
        group = next((g for g in suggestions.groups() if g.signature == signature), None)
        if group is None:
            messages.info(request, "That suggestion has already been dealt with.")
        elif request.POST.get("action") == "reject":
            suggestions.reject(group, by=request.user, school=group.students[0].school)
            messages.success(request, "Understood. This won't be suggested again.")
        else:
            self._confirm(request, group)
        return HttpResponseRedirect(reverse("families:suggestions"))

    def _confirm(self, request, group):
        chosen = set(request.POST.getlist("students"))
        # Only children in the group, whatever the request names.
        students = [s for s in group.students if str(s.pk) in chosen]
        name = request.POST.get("name", "").strip()
        if not name or len(students) < 2:
            messages.error(request, "Give the family a name and choose at least two children.")
            return
        with transaction.atomic():
            family = Family.all_objects.create(
                school_id=students[0].school_id, name=name[:160],
                contact_name=students[0].parent_name[:160],
                contact_phone=students[0].parent_phone,
            )
            for student in students:
                link(family, student, by=request.user)
        messages.success(request, f"{family.name} created with {len(students)} children.")


class AddChildView(ManageFamiliesMixin, View):
    def post(self, request, pk):
        family = get_object_or_404(Family.objects, pk=pk)
        # From the search on the family page: one child, by id, read through the
        # scoped search so it must be a child this account can see.
        if request.POST.get("child"):
            picked = search.chosen([request.POST["child"]])
            if not picked:
                messages.error(request, "That child could not be found.")
                return HttpResponseRedirect(family.get_absolute_url())
            student = picked[0].student
            try:
                link(family, student, by=request.user)
            except FamilyLinkError as refused:
                messages.error(request, str(refused))
            else:
                messages.success(request, f"{student.full_name} added to {family.name}.")
            return HttpResponseRedirect(family.get_absolute_url())
        form = AddChildForm(request.POST)
        if form.is_valid():
            student = form.cleaned_data["student"]
            try:
                link(family, student, by=request.user)
            except FamilyLinkError as refused:
                messages.error(request, str(refused))
            else:
                messages.success(request, f"{student.full_name} added to {family.name}.")
        else:
            messages.error(request, " ".join(form.errors.get("student", [])))
        return HttpResponseRedirect(family.get_absolute_url())


class RemoveChildView(ManageFamiliesMixin, View):
    """POST only. It ends the link and keeps the record, and no money moves."""

    def post(self, request, pk):
        membership = get_object_or_404(
            FamilyMembership.objects.select_related("family", "student"), pk=pk
        )
        unlink(membership, by=request.user)
        messages.success(
            request,
            f"{membership.student.full_name} removed from {membership.family.name}. "
            f"Their record and payments are unchanged.",
        )
        return HttpResponseRedirect(reverse("families:detail", args=[membership.family_id]))
