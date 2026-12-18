"""The school's side of the parent app, at /parent-app/ (module ``parents``)."""

from django.urls import path

from . import staff_views

app_name = "parent_app"

urlpatterns = [
    path("", staff_views.ParentAppView.as_view(), name="index"),
    path("poster/", staff_views.PosterView.as_view(), name="poster"),
    path("pay-codes/", staff_views.PayCodesView.as_view(), name="pay_codes"),
    path("emails.csv", staff_views.ParentEmailsView.as_view(), name="emails"),
]
