"""The two screens: the report, and the same report as a file.

Neither view computes anything. Both resolve the scope, ask
:func:`apps.reports.reporting.build` for a report, and hand it to a renderer --
the template in one case, :mod:`apps.reports.pdf` in the other. That is the whole
reason the download can be trusted: it is not a second implementation of the
page, it is the same structure drawn on paper.

**Who may read it.** ``VIEW_PAYMENTS``, which every role holds -- a bursar
collects against these figures, a principal and a proprietor answer for them.
What differs between roles is not the permission but the *scope*: the
tenant-scoped managers decide which campuses exist for the caller before any of
this runs, so a principal's report covers their campus, a proprietor's covers
their school, and the platform owner's covers the platform. One screen, and the
question it answers narrows itself.
"""

from __future__ import annotations

from django.http import HttpResponse
from django.urls import reverse
from django.views.generic import TemplateView, View

from apps.core.permissions import Capability, CapabilityRequiredMixin

from . import pdf, reporting
from .forms import ReportScopeForm


class ReportAccessMixin(CapabilityRequiredMixin):
    """Signed in, and allowed to see money. Scope does the rest."""

    capability = Capability.VIEW_PAYMENTS

    def report_scope(self) -> reporting.ReportScope:
        if not hasattr(self, "_scope"):
            self._scope = reporting.resolve_scope(
                school_id=self.request.GET.get("school"),
                branch_id=self.request.GET.get("branch"),
            )
        return self._scope

    def build_report(self):
        who = self.request.user.get_full_name() or self.request.user.username
        return reporting.build(self.report_scope(), prepared_for=who)


class ReportsIndexView(ReportAccessMixin, TemplateView):
    """The collections report on screen."""

    template_name = "reports/index.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        scope = self.report_scope()
        context["scope"] = scope
        context["report"] = self.build_report()
        context["scope_form"] = ReportScopeForm(
            data=self.request.GET or None, scope=scope
        )
        # The download has to cover what is on screen, so it carries the same
        # query string rather than a fresh one.
        context["pdf_query"] = self.request.GET.urlencode()
        query = f"?{context['pdf_query']}" if context["pdf_query"] else ""
        context["downloads"] = [
            {"title": "Term summary", "sub": "PDF · for the proprietor",
             "href": reverse("reports:pdf") + query},
            {"title": "Debtors list", "sub": "PDF · by class",
             "href": reverse("reports:debtors_pdf") + query},
            {"title": "Payments ledger", "sub": "PDF · every payment",
             "href": reverse("reports:ledger_pdf") + query},
            {"title": "Class-by-class report", "sub": "PDF",
             "href": reverse("reports:classes_pdf") + query},
        ]
        context["page_title"] = "Reports"
        return context


class ReportPdfView(ReportAccessMixin, View):
    """The same report, as a file.

    ``Content-Disposition: attachment`` rather than ``inline``: the button says
    "Download as PDF", and a browser that opened it in a tab instead would have
    made the button a lie. The filename names the school, the report and the day
    it was generated, so a folder of these is readable without opening any of
    them.
    """

    def get(self, request, *args, **kwargs):
        report = self.build_report()
        response = HttpResponse(pdf.render(report), content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{report.filename}"'
        return response


class ClassCollectionView(ReportAccessMixin, TemplateView):
    """Fee collection class by class: the report's class table, drawn for a phone.

    Same scope and the same figures as the report (see
    :func:`apps.reports.reporting.collection_by_class`). Sorted lowest first by
    default, because the class furthest behind is the one to chase; ``?sort=class``
    keeps roster order.
    """

    template_name = "reports/class_collection.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        scope = self.report_scope()
        data = reporting.collection_by_class(scope)
        by_class_order = self.request.GET.get("sort") == "class"
        rows = data["rows"]
        if not by_class_order:
            rows = sorted(rows, key=lambda row: (row["percent"], row["label"]))
        query = self.request.GET.copy()
        query.pop("sort", None)
        base = query.urlencode()
        context.update(data)
        context["rows"] = rows
        context["scope"] = scope
        context["sort"] = "class" if by_class_order else "lowest"
        context["sort_links"] = [
            {"label": "Lowest first", "key": "lowest",
             "href": "?" + base if base else "?"},
            {"label": "Class order", "key": "class",
             "href": "?" + (base + "&" if base else "") + "sort=class"},
        ]
        context["page_title"] = "Fee collection by class"
        return context


class _ReportDownload(ReportAccessMixin, View):
    """One of the downloads beside the report: a PDF of the same scope."""

    builder = None

    def get(self, request, *args, **kwargs):
        who = request.user.get_full_name() or request.user.get_username()
        report = type(self).builder(self.report_scope(), prepared_for=who)
        response = HttpResponse(pdf.render(report), content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{report.filename}"'
        return response


class DebtorsPdfView(_ReportDownload):
    """Everyone who owes, by class."""

    builder = staticmethod(reporting.debtors)


class ClassesPdfView(_ReportDownload):
    """The report's class tables on their own."""

    builder = staticmethod(reporting.classes_report)


class LedgerPdfView(ReportAccessMixin, View):
    """Every payment in the scope's current term(s), as a PDF."""

    def get(self, request, *args, **kwargs):
        from apps.fees.models import Term
        from apps.payments.models import Payment

        scope = self.report_scope()
        terms = Term.objects.filter(is_current=True, branch_id__in=scope.branch_ids)
        payments = list(
            Payment.objects.filter(term__in=terms, branch_id__in=scope.branch_ids)
            .select_related("student", "student__school_class", "transaction")
            .order_by("date_paid", "id")
        )
        report = reporting.payments_ledger(
            payments,
            scope_label=scope.label,
            period_label=reporting.build_period_label(scope),
            prepared_for=request.user.get_full_name() or request.user.get_username(),
        )
        response = HttpResponse(pdf.render(report), content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{report.filename}"'
        return response
