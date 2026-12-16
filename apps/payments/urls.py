from django.urls import path, reverse_lazy
from django.views.generic import RedirectView

from . import record_views, shared_views, views

app_name = "payments"

urlpatterns = [
    path("", views.PaymentListView.as_view(), name="index"),
    path("ledger.pdf", views.PaymentLedgerPdfView.as_view(), name="ledger_pdf"),
    # One screen records every payment: one child or several, any method.
    path("record/", record_views.RecordPaymentView.as_view(), name="record"),
    path("record/search/", record_views.RecordSearchView.as_view(), name="record_search"),
    path("record/child/", record_views.RecordChildView.as_view(), name="record_child"),
    # The screens it replaced. Old links keep ?student= and ?family= and land on it.
    path("new/", record_views.RecordRedirectView.as_view(), name="new"),
    path("quick/", record_views.RecordRedirectView.as_view(), name="quick"),
    path("<int:pk>/recorded/", record_views.RecordedView.as_view(), name="recorded"),
    # Before the <int:pk> patterns, so these words are never read as ids.
    path("pending/", views.PendingQueueView.as_view(), name="pending"),
    path("<int:pk>/not-in-bank/", views.NotInBankView.as_view(), name="not_in_bank"),
    path("daily/", views.DailyPaymentsView.as_view(), name="daily"),
    path("position/", views.StudentPositionView.as_view(), name="student_position"),
    path("students/search/", views.StudentSearchView.as_view(), name="student_search"),
    # The Outstanding list is gone: the Students class list shows who owes. Old
    # links (notifications, bookmarks) land there instead.
    path(
        "outstanding/",
        RedirectView.as_view(url=reverse_lazy("students:student_list"), permanent=True),
    ),
    path(
        "student/<int:pk>/",
        views.StudentPaymentHistoryView.as_view(),
        name="student_history",
    ),
    path("family/", shared_views.SharedListView.as_view(), name="shared_list"),
    path("family/record/", record_views.RecordRedirectView.as_view(), name="shared_record"),
    path("family/<int:pk>/", shared_views.SharedDetailView.as_view(), name="shared_detail"),
    path(
        "family/<int:pk>/confirm/",
        shared_views.SharedConfirmView.as_view(),
        name="shared_confirm",
    ),
    path("family/<int:pk>/void/", shared_views.SharedVoidView.as_view(), name="shared_void"),
    path(
        "family/<int:pk>/receipt/",
        shared_views.SharedReceiptView.as_view(),
        name="shared_receipt",
    ),
    path(
        "family/<int:pk>/receipt/file/",
        shared_views.SharedReceiptFileView.as_view(),
        name="shared_receipt_file",
    ),
    path("<int:pk>/move/", shared_views.AllocationMoveView.as_view(), name="allocation_move"),
    path("<int:pk>/", views.PaymentDetailView.as_view(), name="payment_detail"),
    path("<int:pk>/edit/", views.PaymentUpdateView.as_view(), name="payment_update"),
    path("<int:pk>/void/", views.PaymentVoidView.as_view(), name="payment_void"),
    path("<int:pk>/receipt/", views.ReceiptView.as_view(), name="receipt"),
    path(
        "<int:pk>/receipt/file/",
        views.ReceiptFileView.as_view(),
        name="receipt_file",
    ),
]
