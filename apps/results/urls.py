from django.urls import path

from . import views

app_name = "results"

urlpatterns = [
    path("", views.ResultsIndexView.as_view(), name="index"),
    path("settings/", views.ResultSettingsView.as_view(), name="settings"),
    path("<int:class_pk>/<int:term_pk>/", views.ClassResultView.as_view(), name="class"),
    path("<int:class_pk>/<int:term_pk>/all.pdf", views.ClassPdfView.as_view(), name="class_pdf"),
    path(
        "<int:class_pk>/<int:term_pk>/subjects/<int:subject_pk>/",
        views.ScoreSheetView.as_view(),
        name="scores",
    ),
    path(
        "<int:class_pk>/<int:term_pk>/students/<int:student_pk>/",
        views.ReportCardView.as_view(),
        name="report",
    ),
    path(
        "<int:class_pk>/<int:term_pk>/students/<int:student_pk>/report.pdf",
        views.ReportPdfView.as_view(),
        name="report_pdf",
    ),
]
