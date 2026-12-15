"""Payment screens: record, the pending queue, history, outstanding, receipt.

No view here filters by school or branch -- ``Payment.objects`` is tenant-scoped
like every other feature model, so a list is already narrowed and another
branch's payment 404s.

Nothing on these screens stores a balance. Every figure is derived through
:mod:`apps.payments.balances`, which is why confirming a pending receipt or
voiding a payment moves the student's balance, the outstanding list, the bursar's
dashboard and messaging's "parents who owe" in the same instant, with no
recalculation step anywhere.
"""

from __future__ import annotations

from decimal import Decimal

from django.apps import apps as django_apps
from django.contrib import messages as flash
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import Http404, HttpResponseRedirect, JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.views.generic import (
    CreateView,
    DetailView,
    FormView,
    ListView,
    TemplateView,
    UpdateView,
    View,
)

from apps.audit.recording import history_for
from apps.core.files import DOCUMENT_TYPES, stream_stored_file
from apps.core.permissions import Capability, CapabilityRequiredMixin, has_capability
from apps.fees.models import Term
from apps.students import fees
from apps.students.models import Student, StudentStatus

from . import allocation, balances, duplicates, shared
from .forms import (
    SEARCH_MIN_LENGTH,
    ConfirmedPaymentNotesForm,
    PaymentFilterForm,
    PaymentForm,
    PendingConfirmForm,
    VoidForm,
    picker_options,
    student_from_picker,
)
from .models import (
    Payment, PaymentLabel, PaymentMethod, PaymentStatus, PaymentTransaction, TransactionKind,
)
from .rows import TransactionRow

ZERO = Decimal("0")


class ViewPaymentsMixin(CapabilityRequiredMixin):
    capability = Capability.VIEW_PAYMENTS


class RecordPaymentsMixin(CapabilityRequiredMixin):
    """The bursar's core job, and the leadership roles above them."""

    capability = Capability.RECORD_PAYMENTS


class VoidPaymentsMixin(CapabilityRequiredMixin):
    """Reversing confirmed money is supervisory -- principal and owner only."""

    capability = Capability.VOID_PAYMENTS


class TermMixin:
    """The term these screens are about: the branch's current one."""

    def current_term(self) -> Term | None:
        if not hasattr(self, "_term"):
            self._term = Term.objects.filter(is_current=True).first()
        return self._term


# ===========================================================================
# Branch-wide list
# ===========================================================================


class PaymentListView(ViewPaymentsMixin, TermMixin, ListView):
    """Every payment transaction: one child's payment or a whole family's.

    A row is a ``PaymentTransaction``. A family payment is one row however many
    children it was shared between, and it is listed even before it is shared.
    The filters still work on the children's ``Payment`` rows (class, "for",
    term), and a transaction is listed when any of its rows match. A family
    payment with nothing shared yet has no child, so it is listed only while no
    child-level filter is on.
    """

    model = PaymentTransaction
    template_name = "payments/payment_list.html"
    context_object_name = "transactions"
    paginate_by = 25

    #: Filters that are about a child, which unshared family money has none of.
    CHILD_FILTERS = ("label", "school_class")

    def get_filter_form(self) -> PaymentFilterForm:
        if not hasattr(self, "_filter_form"):
            self._filter_form = PaymentFilterForm(data=self.request.GET or None)
            self._filter_form.is_valid()
        return self._filter_form

    def filters(self) -> dict:
        form = self.get_filter_form()
        return form.cleaned_data if form.is_bound and form.is_valid() else {}

    def chosen_term(self) -> str:
        return self.filters().get("term") or PaymentFilterForm.CURRENT_TERM

    def get_queryset(self):
        return self._transactions()

    def _filtered(self):
        """The children's payment rows the filters select."""
        queryset = Payment.objects.select_related(
            "student", "student__school_class", "term", "recorded_by",
            "transaction", "transaction__family",
        ).order_by("-date_paid", "-id")
        filters = self.filters()
        term = filters.get("q")
        if term:
            queryset = queryset.filter(
                Q(student__first_name__icontains=term)
                | Q(student__last_name__icontains=term)
                | Q(student__admission_number__icontains=term)
                | Q(reference__icontains=term)
                | Q(transaction__family__name__icontains=term)
            )
        for field in ("status", "label", "method"):
            if filters.get(field):
                queryset = queryset.filter(**{field: filters[field]})
        if filters.get("school_class"):
            queryset = queryset.filter(student__school_class=filters["school_class"])
        chosen_term = self.chosen_term()
        if chosen_term == PaymentFilterForm.CURRENT_TERM:
            # Each campus's own current term, so a proprietor sees every campus.
            queryset = queryset.filter(term__is_current=True)
        elif chosen_term != PaymentFilterForm.ALL_TERMS:
            queryset = queryset.filter(term_id=chosen_term)
        if filters.get("since"):
            queryset = queryset.filter(date_paid__gte=filters["since"])
        if filters.get("until"):
            queryset = queryset.filter(date_paid__lte=filters["until"])
        return queryset

    def lists_unshared(self) -> bool:
        """Whether family money not yet shared can match the filters at all."""
        filters = self.filters()
        if any(filters.get(name) for name in self.CHILD_FILTERS):
            return False
        return self.chosen_term() in (
            PaymentFilterForm.CURRENT_TERM, PaymentFilterForm.ALL_TERMS
        )

    def _unshared(self):
        """Family payments with no child's row yet, by the filters they can meet."""
        queryset = PaymentTransaction.objects.filter(
            kind=TransactionKind.FAMILY, allocations__isnull=True
        )
        filters = self.filters()
        if filters.get("q"):
            queryset = queryset.filter(
                Q(reference__icontains=filters["q"])
                | Q(family__name__icontains=filters["q"])
                | Q(payer_name__icontains=filters["q"])
            )
        for field in ("status", "method"):
            if filters.get(field):
                queryset = queryset.filter(**{field: filters[field]})
        if filters.get("since"):
            queryset = queryset.filter(date_paid__gte=filters["since"])
        if filters.get("until"):
            queryset = queryset.filter(date_paid__lte=filters["until"])
        return queryset

    def _transactions(self):
        if not hasattr(self, "_transaction_qs"):
            matching = Q(pk__in=self._filtered().values("transaction_id"))
            if self.lists_unshared():
                matching |= Q(pk__in=self._unshared().values("pk"))
            self._transaction_qs = (
                PaymentTransaction.objects.filter(matching)
                .select_related("family")
                .order_by("-date_paid", "-id")
            )
        return self._transaction_qs

    def rows(self, transactions) -> list[TransactionRow]:
        """What each row on the page says, in two queries however long the page."""
        transactions = list(transactions)
        children: dict[int, list[Payment]] = {}
        for payment in Payment.all_objects.filter(
            transaction__in=[t.pk for t in transactions]
        ).select_related("student", "student__school_class").order_by("pk"):
            children.setdefault(payment.transaction_id, []).append(payment)
        return [TransactionRow.of(txn, children.get(txn.pk, [])) for txn in transactions]

    def totals(self) -> dict:
        """What the filters selected, not just the page on screen.

        The children's rows, plus family money that is still waiting to be shared
        -- received all the same, and in no child's row yet.
        """
        totals = self._filtered().aggregate(
            confirmed=Sum("amount", filter=Q(status=PaymentStatus.CONFIRMED)),
            pending=Sum("amount", filter=Q(status=PaymentStatus.PENDING)),
        )
        confirmed = totals["confirmed"] or ZERO
        pending = totals["pending"] or ZERO
        if self.lists_unshared():
            for txn in self._transactions().filter(kind=TransactionKind.FAMILY).exclude(
                status=PaymentStatus.VOID
            ):
                waiting = txn.unallocated
                if txn.status == PaymentStatus.CONFIRMED:
                    confirmed += waiting
                else:
                    pending += waiting
        return {
            "confirmed_total": confirmed,
            "pending_total": pending,
            "pending_count": self._transactions().filter(
                status=PaymentStatus.PENDING
            ).count(),
        }

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["rows"] = self.rows(context["transactions"])
        # The children's rows behind the list, for anything that asks per child.
        context["payments"] = self._filtered()
        context["filter_form"] = self.get_filter_form()
        context["is_filtered"] = any(
            self.request.GET.get(name)
            for name in ("q", "status", "label", "method", "since", "until", "school_class")
        ) or self.request.GET.get("term", "current") != "current"
        context.update(self.totals())
        context["term"] = self.current_term()
        filters = self.filters()
        chosen_term = self.chosen_term()
        form = self.get_filter_form()
        context["chosen_term"] = chosen_term
        context["term_label"] = dict(form.fields["term"].choices).get(chosen_term, "This term")
        if chosen_term == PaymentFilterForm.CURRENT_TERM:
            # What is still owed this term, by the same rule as the Outstanding page,
            # narrowed to the chosen class.
            students = Student.objects.filter(status=StudentStatus.ACTIVE).select_related(
                "school_class", "branch"
            )
            if filters.get("school_class"):
                students = students.filter(school_class=filters["school_class"])
            context["outstanding_total"] = sum(
                (row.owed for row in balances.outstanding(students)), ZERO
            )
        context["download_query"] = self.request.GET.urlencode()
        context["status_selected"] = self.request.GET.get("status", "")
        context["page_title"] = "Payments"
        return context


class PaymentLedgerPdfView(PaymentListView):
    """The Payments page's Download: every payment its filters select, as a PDF."""

    def get(self, request, *args, **kwargs):
        from django.http import HttpResponse

        from apps.reports import pdf, reporting

        report = reporting.payments_ledger(
            list(self._filtered().order_by("date_paid", "id")),
            scope_label=reporting.scope_label_for(request.user),
            period_label=self.ledger_period(),
            prepared_for=request.user.get_full_name() or request.user.get_username(),
        )
        response = HttpResponse(pdf.render(report), content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{report.filename}"'
        return response

    def ledger_period(self) -> str:
        form = self.get_filter_form()
        filters = self.filters()
        chosen = self.chosen_term()
        label = dict(form.fields["term"].choices).get(chosen, "This term")
        if filters.get("school_class"):
            label += f" · {filters['school_class'].display_name}"
        return label


class DailyPaymentsView(ViewPaymentsMixin, ListView):
    """One day's payments: what was collected, how, and who recorded it.

    The day is the date the money was paid (``date_paid``), today unless
    ``?date=`` names another. Voided payments are listed, struck through, and
    never counted. Campus staff see their own campus, as on every payments
    screen, because the queryset is the tenant-scoped one.
    """

    model = Payment
    template_name = "payments/daily.html"
    context_object_name = "payments"

    def day(self):
        from datetime import date

        from django.utils import timezone

        if not hasattr(self, "_day"):
            today = timezone.localdate()
            try:
                wanted = date.fromisoformat(self.request.GET.get("date", ""))
            except ValueError:
                wanted = today
            # Nothing has been collected on a day that has not happened.
            self._day = min(wanted, today)
        return self._day

    def get_queryset(self):
        return (
            super().get_queryset().filter(date_paid=self.day())
            .select_related("student", "student__school_class", "recorded_by",
                            "transaction", "transaction__family")
            .order_by("-created_at", "-id")
        )

    def get_context_data(self, **kwargs):
        from datetime import timedelta

        from django.utils import timezone

        context = super().get_context_data(**kwargs)
        day, today = self.day(), timezone.localdate()
        rows = list(context["payments"])
        counted = [p for p in rows if p.status != PaymentStatus.VOID]
        confirmed = [p for p in counted if p.status == PaymentStatus.CONFIRMED]
        pending = [p for p in counted if p.status == PaymentStatus.PENDING]

        def breakdown(label_of):
            groups: dict[str, list] = {}
            for payment in counted:
                groups.setdefault(label_of(payment), []).append(payment)
            return sorted(
                ({"label": label, "count": len(items),
                  "total": sum((p.amount for p in items), ZERO)}
                 for label, items in groups.items()),
                key=lambda row: row["total"], reverse=True,
            )

        def recorder(payment):
            person = payment.recorded_by
            if person is None:
                return "Not recorded by a person"
            return person.get_full_name() or person.get_username()

        context.update(
            day=day,
            is_today=day == today,
            previous_day=day - timedelta(days=1),
            next_day=day + timedelta(days=1) if day < today else None,
            today=today,
            collected_total=sum((p.amount for p in counted), ZERO),
            confirmed_total=sum((p.amount for p in confirmed), ZERO),
            pending_total=sum((p.amount for p in pending), ZERO),
            payment_count=len(counted),
            pending_count=len(pending),
            by_method=breakdown(lambda p: p.get_method_display()),
            by_recorder=breakdown(recorder),
            can_record=has_capability(self.request.user, Capability.RECORD_PAYMENTS),
            page_title="Daily payments",
        )
        return context


class PendingQueueView(ViewPaymentsMixin, ListView):
    """Receipts handed in and waiting to be checked.

    The client's flow in one screen: a payment arrives with an attachment and
    a best guess at who it belongs to, and the bursar opens it, corrects the
    student, label and amount against the slip, and confirms.
    """

    model = Payment
    template_name = "payments/pending_queue.html"
    context_object_name = "payments"

    def get_queryset(self):
        return (
            super()
            .get_queryset()
            .filter(status=PaymentStatus.PENDING)
            .select_related("student", "student__school_class", "term")
            # Oldest first: a queue is worked from the front.
            .order_by("date_paid", "id")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rows = list(context["payments"])
        context["pending_total"] = sum((p.amount for p in rows), ZERO)
        context["can_record"] = "record_payments" in _capabilities(self.request)
        if "view_families" in _capabilities(self.request):
            context["shared_pending"] = (
                shared.transactions().filter(status=PaymentStatus.PENDING).count()
            )
        context["page_title"] = "Pending receipts"
        return context


# ===========================================================================
# Recording and confirming
# ===========================================================================


#: The ways money reaches the bursary, as the Record Payment hub lists them. The key
#: is the ``?method=`` the payment form reads; ``slip`` is a bank transfer recorded
#: from the parent's teller or transfer receipt, with the receipt asked for first.
RECORD_METHODS = (
    {
        "key": "cash",
        "method": PaymentMethod.CASH,
        "title": "Cash at the Bursary",
        "sub": "Record cash received and issue a numbered receipt",
        "icon": "M3 7h18v10H3zM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6M6 10v.01M18 14v.01",
        "confirm": True,
    },
    {
        "key": "transfer",
        "method": PaymentMethod.TRANSFER,
        "title": "Transfer to School Account",
        "sub": "Enter amount, date and the bank reference from the parent",
        "icon": "M3 10l9-6 9 6M5 10v8M19 10v8M3 21h18M9 14h6M13 12l2 2-2 2",
        "confirm": False,
    },
    {
        "key": "pos",
        "method": PaymentMethod.POS,
        "title": "POS / Card Payment",
        "sub": "Record a card payment taken at school",
        "icon": "M6 3h12v18H6zM9 7h6v4H9zM9 15h.01M12 15h.01M15 15h.01M9 18h6",
        "confirm": True,
    },
    {
        "key": "slip",
        "method": PaymentMethod.TRANSFER,
        "title": "Upload Payment Slip",
        "sub": "Attach a parent's teller or transfer receipt",
        "icon": "M4 8h3l2-3h6l2 3h3v11H4zM12 16a3 3 0 1 0 0-6 3 3 0 0 0 0 6",
        "confirm": False,
    },
)
RECORD_METHODS_BY_KEY = {entry["key"]: entry for entry in RECORD_METHODS}

#: How many students the hub's search lists at once.
HUB_SEARCH_LIMIT = 8


class RecordHubView(RecordPaymentsMixin, TemplateView):
    """Record Payment: pick the child, then how the money came in.

    Every method opens the same payment form (``payments:record``) with the method
    already chosen and the child already named, so nothing about recording,
    checking or confirming a payment is done twice. Receipts already handed in and
    waiting for a check are one tap away at the top.
    """

    template_name = "payments/record_hub.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        student = None
        requested = self.request.GET.get("student", "")
        if requested.isdigit():
            student = (
                Student.objects.filter(pk=requested, status=StudentStatus.ACTIVE)
                .select_related("school_class")
                .first()
            )
        query = self.request.GET.get("q", "").strip()
        matches = []
        if query and student is None:
            matches = list(
                Student.objects.filter(status=StudentStatus.ACTIVE)
                .filter(
                    Q(first_name__icontains=query)
                    | Q(last_name__icontains=query)
                    | Q(other_names__icontains=query)
                    | Q(admission_number__icontains=query)
                )
                .select_related("school_class")
                .order_by("last_name", "first_name")[:HUB_SEARCH_LIMIT]
            )
        record_url = reverse("payments:record")
        context["methods"] = [
            {
                **entry,
                "href": f"{record_url}?method={entry['key']}"
                + (f"&student={student.pk}" if student else ""),
            }
            for entry in RECORD_METHODS
        ]
        context["student"] = student
        context["position"] = fees.position_for(student) if student else None
        context["query"] = query
        context["matches"] = matches
        context["pending_count"] = Payment.objects.filter(
            status=PaymentStatus.PENDING
        ).count()
        context["can_family"] = "view_families" in _capabilities(self.request)
        context["page_title"] = "Record Payment"
        return context


class PaymentCreateView(RecordPaymentsMixin, TermMixin, CreateView):
    """Take a payment at the bursary window."""

    model = Payment
    form_class = PaymentForm
    template_name = "payments/payment_form.html"

    def get_initial(self):
        initial = super().get_initial()
        # Arrive from a student's page and they are already filled in.
        requested = self.request.GET.get("student")
        if requested:
            from apps.students.models import Student

            student = Student.objects.filter(pk=requested).first()
            if student is not None:
                initial["student"] = student
        # From the hub: the way the money came in, chosen already.
        chosen = RECORD_METHODS_BY_KEY.get(self.request.GET.get("method", ""))
        if chosen is not None:
            initial["method"] = chosen["method"]
            initial["confirm_now"] = chosen["confirm"]
        return initial

    def chosen_method(self):
        return RECORD_METHODS_BY_KEY.get(self.request.GET.get("method", ""))

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        chosen = self.chosen_method()
        context["page_title"] = chosen["title"] if chosen else "Record a payment"
        context["method_key"] = chosen["key"] if chosen else ""
        context["verb"] = "Save for checking"
        context["verb_confirming"] = (
            "Record & issue receipt" if chosen else "Record and confirm"
        )
        context["term"] = self.current_term()
        context["position"] = _position_for_form(context["form"])
        context["position_student"] = _student_for_form(context["form"])
        return context

    def form_valid(self, form):
        cleaned = form.cleaned_data
        with transaction.atomic():
            duplicates.lock_row(Student, cleaned["student"].pk)
            twin = duplicates.recent_twin(
                Payment.all_objects.filter(
                    student=cleaned["student"],
                    amount=cleaned["amount"],
                    date_paid=cleaned["date_paid"],
                    label=cleaned["label"],
                    method=cleaned["method"],
                    reference=cleaned["reference"],
                ),
                recorded_by=self.request.user,
            )
            if twin is None:
                self.object = form.save(user=self.request.user)
        if twin is not None:
            self.object = twin
            flash.info(
                self.request,
                f"{_naira(twin.amount)} for {twin.student.full_name} was already "
                f"recorded a moment ago, so it was not added again.",
            )
        else:
            _announce(self.request, self.object, recorded=True)
        return HttpResponseRedirect(self.get_success_url())

    def get_success_url(self):
        if self.object.status == PaymentStatus.CONFIRMED:
            # Straight to the receipt: the parent is still standing there.
            return reverse("payments:receipt", args=[self.object.pk])
        return reverse("payments:pending")


class StudentPositionView(RecordPaymentsMixin, TemplateView):
    """The "Where they stand" panel for whoever the picker now names.

    Fetched by the record form as the bursar picks a student, and swapped into
    the panel in place -- so the balance is on screen before the amount is
    typed, not after the form is submitted. The fragment is the same partial
    the form renders on load, so the two can never disagree.

    Tenant-scoped through the picker's own lookup: an admission number from
    another school names nobody here, and the panel falls back to its prompt.
    """

    template_name = "payments/_position_panel.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        student = student_from_picker(self.request.GET.get("student"))
        context["position"] = fees.position_for(student) if student else None
        context["position_student"] = student
        return context


class StudentSearchView(RecordPaymentsMixin, View):
    """Picker options for what has been typed so far, as JSON.

    Tenant-scoped through ``picker_options``, and it answers with the same text the
    form accepts, so choosing a result always names exactly that child.
    """

    def get(self, request):
        query = request.GET.get("q", "").strip()
        results = picker_options(query) if len(query) >= SEARCH_MIN_LENGTH else []
        return JsonResponse({"results": results})


class PaymentUpdateView(RecordPaymentsMixin, TermMixin, UpdateView):
    """Correct a payment, and confirm it if it was pending.

    Reached both from the pending queue and from a payment's own page. A
    voided payment is not editable -- it is a closed record, and the way to
    change it is to record the correct payment afresh.

    Once confirmed, changing the money reverses it as surely as voiding does, so
    it takes the same capability. Without it, only the description can change.
    """

    model = Payment
    template_name = "payments/payment_form.html"

    def get_queryset(self):
        return (
            super()
            .get_queryset()
            .exclude(status=PaymentStatus.VOID)
            .select_related("student", "term")
        )

    def dispatch(self, request, *args, **kwargs):
        # One child's share of a larger sum. Correcting it alone could hand out more
        # than came in, so it is voided and allocated again instead.
        if request.user.is_authenticated and has_capability(
            request.user, self.capability
        ):
            payment = self.get_object()
            if payment.transaction and payment.transaction.is_shared:
                flash.error(
                    request,
                    "This is a share of a larger payment, so it can't be edited on its "
                    "own. Void it to return the money to the payment, then allocate it "
                    "again.",
                )
                return HttpResponseRedirect(payment.get_absolute_url())
        return super().dispatch(request, *args, **kwargs)

    def _money_is_locked(self) -> bool:
        return self.object.status == PaymentStatus.CONFIRMED and not has_capability(
            self.request.user, Capability.VOID_PAYMENTS
        )

    def get_form_class(self):
        if self.object.status == PaymentStatus.PENDING:
            return PendingConfirmForm
        if self._money_is_locked():
            return ConfirmedPaymentNotesForm
        return PaymentForm

    def get_template_names(self):
        if self._money_is_locked():
            return ["payments/payment_notes_form.html"]
        return [self.template_name]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        pending = self.object.status == PaymentStatus.PENDING
        context["page_title"] = (
            "Check this receipt" if pending else "Edit payment"
        )
        context["verb"] = "Confirm payment" if pending else "Save changes"
        context["reviewing"] = pending
        context["term"] = self.object.term
        context["position"] = _position_for_form(context["form"])
        context["position_student"] = _student_for_form(context["form"])
        return context

    def form_valid(self, form):
        was_pending = self.object.status == PaymentStatus.PENDING
        self.object = form.save(user=self.request.user)
        _announce(self.request, self.object, recorded=False, confirmed=was_pending)
        return HttpResponseRedirect(self.get_success_url())

    def get_success_url(self):
        if self.object.status == PaymentStatus.CONFIRMED:
            return reverse("payments:receipt", args=[self.object.pk])
        return reverse("payments:pending")


def intake_portion(payment) -> Decimal:
    """Admission money paid in the same lump as ``payment``, or zero.

    An enrolment payment is divided between this ledger and the admissions one
    (see apps/admissions/split.py). The receipt and the detail screen show the
    whole sum the parent handed over, so they ask for the other half here.
    Resolved through the app registry: payments does not depend on admissions.
    """
    if not django_apps.is_installed("apps.admissions"):
        return Decimal("0")
    from apps.admissions.split import intake_total_for

    return intake_total_for(payment)


class PaymentDetailView(ViewPaymentsMixin, DetailView):
    """One payment, its attachment, and the balance it moved."""

    model = Payment
    template_name = "payments/payment_detail.html"
    context_object_name = "payment"

    def get_queryset(self):
        return super().get_queryset().select_related(
            "student", "student__school_class", "term", "recorded_by",
            "confirmed_by", "voided_by",
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        payment = self.object
        context["position"] = fees.position_for(payment.student)
        context["can_void"] = (
            "void_payments" in _capabilities(self.request)
            and payment.status == PaymentStatus.CONFIRMED
        )
        context["can_record"] = "record_payments" in _capabilities(self.request)
        context["intake_portion"] = intake_portion(payment)
        context["received_total"] = payment.amount + context["intake_portion"]
        context["history"] = history_for("payments.Payment", payment.pk)
        txn = payment.transaction
        if txn is not None and txn.is_shared:
            context["shared_txn"] = txn
            # The money can be at a campus this account can't open.
            context["shared_txn_opens"] = PaymentTransaction.objects.filter(pk=txn.pk).exists()
        context["page_title"] = f"Payment {payment.receipt_number}"
        return context


class PaymentVoidView(VoidPaymentsMixin, FormView):
    """Reverse a confirmed payment. Never deletes it."""

    form_class = VoidForm
    template_name = "payments/payment_confirm_void.html"

    def get_payment(self) -> Payment:
        """Resolved lazily, so the capability check runs first: a bursar gets
        the 403 they are owed rather than a 404 that hides why."""
        from django.shortcuts import get_object_or_404

        if not hasattr(self, "_payment"):
            self._payment = get_object_or_404(
                Payment.objects.select_related("student", "term"),
                pk=self.kwargs["pk"],
            )
        return self._payment

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        payment = self.get_payment()
        position = fees.position_for(payment.student)
        context["payment"] = payment
        context["position"] = position
        # Worked out here rather than with the `add` template filter, which
        # coerces through int() and would quietly drop the kobo.
        context["outstanding_after"] = (
            position.outstanding + payment.amount
            if payment.status == PaymentStatus.CONFIRMED
            else position.outstanding
        )
        context["already_void"] = payment.status == PaymentStatus.VOID
        context["page_title"] = f"Void {payment.receipt_number}"
        return context

    def form_valid(self, form):
        payment = self.get_payment()
        if payment.status == PaymentStatus.VOID:
            flash.info(self.request, "That payment was already voided.")
            return HttpResponseRedirect(payment.get_absolute_url())

        # Shares of a family payment take its lock, like every other change to it.
        if payment.transaction and payment.transaction.is_shared:
            payment = allocation.void_allocation(
                payment, actor=self.request.user, reason=form.cleaned_data["reason"]
            )
        else:
            payment.void(by=self.request.user, reason=form.cleaned_data["reason"])
        position = fees.position_for(payment.student)
        flash.warning(
            self.request,
            f"{payment.receipt_number} voided. {payment.student.full_name}'s "
            f"balance is now {_naira(position.outstanding)}.",
        )
        return HttpResponseRedirect(payment.get_absolute_url())


# ===========================================================================
# Balances and receipts
# ===========================================================================


class ReceiptView(ViewPaymentsMixin, DetailView):
    """A printable receipt for a confirmed payment.

    Plain HTML with a print stylesheet rather than a generated PDF: the browser
    already knows how to print and how to save as PDF, and adding a PDF library
    to the pilot would be a dependency the school has to keep working for a
    page that is one page long.
    """

    model = Payment
    template_name = "payments/receipt.html"
    context_object_name = "payment"

    def get_queryset(self):
        return super().get_queryset().select_related(
            "student", "student__school_class", "student__branch", "term",
            "recorded_by", "confirmed_by",
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        payment = self.object
        position = fees.position_for(payment.student)
        context["position"] = position
        # What was still owed the moment this payment was taken -- not what is
        # owed now, which may have moved since the parent walked away.
        context["running_balance"] = balances.running_balance(payment)
        context["school"] = payment.student.branch.school
        context["intake_portion"] = intake_portion(payment)
        context["received_total"] = payment.amount + context["intake_portion"]
        if payment.transaction and payment.transaction.is_shared:
            context["shared_txn"] = payment.transaction
        context["page_title"] = f"Receipt {payment.receipt_number}"
        # The child's pay code, so the next payment can quote it in the narration.
        from apps.core import modules
        from apps.parents.services import pay_code_for

        if "parents" in modules.enabled_for_school(payment.school_id):
            context["pay_code"] = pay_code_for(payment.student)
        return context


class ReceiptFileView(ViewPaymentsMixin, View):
    """The attached slip itself, behind the same gate as the payment.

    The storage URL would open for anyone holding it; this one only opens for a
    signed-in account that can see payments, and only for a payment in its own
    school -- ``Payment.objects`` is tenant-scoped, so another school's id 404s.
    Streamed from whichever storage backend holds it, local disk or bucket.
    """

    def get(self, request, pk):
        payment = Payment.objects.filter(pk=pk).first()
        if payment is None or not payment.receipt:
            raise Http404("No receipt is attached to that payment.")
        # A parent's bank slip is personal financial data.
        return stream_stored_file(
            payment.receipt,
            inline_types=DOCUMENT_TYPES,
            cache_control="private, no-store",
        )


class StudentPaymentHistoryView(ViewPaymentsMixin, DetailView):
    """A student's full payment history, when the detail page's card is not enough."""

    template_name = "payments/student_history.html"
    context_object_name = "student"

    def get_queryset(self):
        from apps.students.models import Student

        return Student.objects.select_related("school_class", "branch")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        student = self.object
        context["payments"] = list(
            Payment.objects.filter(student=student).select_related(
                "term", "recorded_by"
            )
        )
        context["position"] = fees.position_for(student)
        context["can_record"] = "record_payments" in _capabilities(self.request)
        context["page_title"] = f"Payments — {student.full_name}"
        return context


# ===========================================================================
# Helpers
# ===========================================================================


def _capabilities(request) -> set[str]:
    from apps.core.permissions import capabilities_of

    return {c.value for c in capabilities_of(request.user)}


def _naira(amount: Decimal) -> str:
    from apps.core.templatetags.money import naira

    return naira(amount)


def _student_for_form(form):
    """Who the form is pointed at, for naming them beside their balance."""
    if "student" in form.fields:
        return student_from_picker(form["student"].value())
    return form.instance.student if form.instance.pk else None


def _position_for_form(form):
    """The fee position of whoever the form is currently pointed at.

    Shown next to the amount field so the bursar can see what is owed while
    typing what was paid -- the number they are most likely to be checking
    against.
    """
    # Unbound, this is the initial Student; bound, it is whatever was typed --
    # the picker's text, which only the picker's own lookup can resolve. A form
    # with the money locked has no picker at all, only the payment's own student.
    student = (
        student_from_picker(form["student"].value())
        if "student" in form.fields
        else None
    )
    if student is not None:
        return fees.position_for(student)
    if getattr(form, "instance", None) is not None and form.instance.student_id:
        return fees.position_for(form.instance.student)
    return None


def _announce(request, payment: Payment, *, recorded: bool, confirmed: bool = False):
    """Say what happened, and what it did to the balance.

    The balance is the reason the bursar is here, so it goes in the message
    rather than being something they have to navigate to and check.
    """
    position = fees.position_for(payment.student)
    name = payment.student.full_name

    if payment.status == PaymentStatus.PENDING:
        flash.success(
            request,
            f"{_naira(payment.amount)} held as pending for {name}. It does not "
            f"count toward their balance until it is confirmed.",
        )
        return

    verb = "recorded" if recorded else ("confirmed" if confirmed else "updated")
    balance_note = (
        f"{name} now owes {_naira(position.outstanding)}."
        if position.is_priced
        else f"{name}'s class has no fees set this term, so there is no balance "
             f"to update."
    )
    flash.success(
        request,
        f"{_naira(payment.amount)} {verb} for {name}. {balance_note}",
    )


# ===========================================================================
# Record a payment, the short way (design/schoolcord-prototype.html, 10 and 11)
# ===========================================================================


def _typed_amount(value) -> Decimal | None:
    """"50,000" or "₦50000" as a Decimal; ``None`` for anything else, negatives included."""
    import re
    from decimal import InvalidOperation

    text = str(value or "").strip()
    if not text or "-" in text:
        return None
    cleaned = re.sub(r"[^\d.]", "", text)
    try:
        return Decimal(cleaned).quantize(Decimal("0.01")) if cleaned else None
    except InvalidOperation:
        return None


class QuickRecordView(RecordPaymentsMixin, TemplateView):
    """A transfer the office has found in the account: student, amount, done.

    Recorded as a confirmed bank transfer through the same ``PaymentForm`` the
    full form uses, so the term, the receipt and the audit trail are the same.
    The amount is checked here too: more than nothing, no more than the balance.
    Students come from ``Student.objects``, scoped to this user's school and campus,
    so a student id from another school names nobody.
    """

    template_name = "payments/quick_record.html"

    def dispatch(self, request, *args, **kwargs):
        # School staff only. The platform role holds RECORD_PAYMENTS too, but this
        # list would be every school's children at once; it has the full form.
        if request.user.is_authenticated and not getattr(request.user, "school_id", None):
            from django.core.exceptions import PermissionDenied

            raise PermissionDenied("Record payments from a school's own account.")
        return super().dispatch(request, *args, **kwargs)

    def _rows(self):
        from apps.students import overview

        rows = overview.rows_for(
            Student.objects.filter(status=StudentStatus.ACTIVE).select_related("school_class", "branch")
        )
        rows.sort(key=lambda row: (not row.owes, row.student.last_name, row.student.first_name))
        return rows

    def _render(self, rows, chosen=None, amount="", error="", status=200):
        context = self.get_context_data(
            rows=rows, chosen=chosen, amount=amount, error=error, page_title="Record a payment",
        )
        return self.render_to_response(context, status=status)

    def _chosen(self, rows, pk):
        return next((row for row in rows if str(row.student.pk) == str(pk)), None)

    def get(self, request, *args, **kwargs):
        rows = self._rows()
        chosen = self._chosen(rows, request.GET.get("student")) or next(
            (row for row in rows if row.owes), rows[0] if rows else None
        )
        return self._render(rows, chosen, f"{chosen.owed:.0f}" if chosen and chosen.owes else "")

    def post(self, request, *args, **kwargs):
        from .forms import picker_label

        rows = self._rows()
        chosen = self._chosen(rows, request.POST.get("student"))
        typed = request.POST.get("amount", "")
        if chosen is None:
            return self._render(rows, None, typed, "Choose the student this payment is for.", 400)
        if not chosen.owes:
            return self._render(rows, chosen, typed, "Nothing is owed for this student.", 400)
        amount = _typed_amount(typed)
        if amount is None or amount <= 0 or amount > chosen.owed:
            return self._render(
                rows, chosen, typed,
                f"Enter an amount between ₦1 and {_naira(chosen.owed)}.", 400,
            )
        form = PaymentForm(data={
            "student": picker_label(chosen.student, with_campus=True),
            "amount": str(amount),
            "date_paid": timezone.localdate().strftime("%d/%m/%Y"),
            "label": PaymentLabel.SCHOOL_FEES,
            "method": PaymentMethod.TRANSFER,
            "reference": "",
            "note": "",
            "confirm_now": "on",
        })
        if not form.is_valid():
            message = " ".join(str(e) for errors in form.errors.values() for e in errors)
            return self._render(rows, chosen, typed, message, 400)
        with transaction.atomic():
            duplicates.lock_row(Student, chosen.student.pk)
            payment = form.save(user=request.user)
        return HttpResponseRedirect(reverse("payments:recorded", args=[payment.pk]))


class RecordedView(RecordPaymentsMixin, TemplateView):
    """"Checked, then receipted": what was recorded and the balance now."""

    template_name = "payments/recorded.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        payment = (
            Payment.objects.select_related("student__school_class", "term")
            .filter(pk=self.kwargs["pk"]).first()
        )
        if payment is None:
            raise Http404("No such payment.")
        position = fees.position_for(payment.student)
        term = payment.term
        context.update({
            "payment": payment,
            "left": position.total_owed,
            "term_word": term.get_sequence_display().lower() if term else "term",
            "page_title": "Checked, then receipted",
        })
        return context
