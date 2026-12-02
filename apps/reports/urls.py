from django.urls import path

from . import views

app_name = "reports"

urlpatterns = [
    path("", views.ReportsIndexView.as_view(), name="index"),
    # The report's class table on its own, for a phone.
    path("classes/", views.ClassCollectionView.as_view(), name="by_class"),
    # The same report the page above shows, as a file. Deliberately a URL of its
    # own rather than a ?format=pdf on the page: it is a different content type
    # with a different disposition, and a download that shares a URL with a
    # screen is one a browser will eventually cache as the other.
    path("collections.pdf", views.ReportPdfView.as_view(), name="pdf"),
    path("debtors.pdf", views.DebtorsPdfView.as_view(), name="debtors_pdf"),
    path("ledger.pdf", views.LedgerPdfView.as_view(), name="ledger_pdf"),
    path("classes.pdf", views.ClassesPdfView.as_view(), name="classes_pdf"),
]
