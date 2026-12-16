"""The parents' pages, at /parents/. No sign-in; see views.py.

Older addresses (sign-in, find-child-by-name, home, the old pay steps) stay and
redirect to the pay-code flow, so links already sent to parents keep working.
"""

from django.urls import path
from django.views.generic import RedirectView

from . import views

app_name = "parents"

urlpatterns = [
    path("", views.StartView.as_view(), name="start"),
    path("schools/", views.FindSchoolView.as_view(), name="find_school"),
    path("schools/<slug:slug>/", views.SchoolCodeView.as_view(), name="school"),
    path("schools/<slug:slug>/add-my-number/", views.AskNumberView.as_view(), name="ask_number"),
    path("code/", views.PayCodeView.as_view(), name="paycode"),
    path("pay/", views.PayView.as_view(), name="pay"),
    path("receipts/<str:reference>/", views.ReceiptView.as_view(), name="receipt"),

    # Retired: redirect.
    path("sign-in/", views.RetiredView.as_view(), name="signin"),
    path("sign-out/", views.RetiredView.as_view(), name="signout"),
    path("home/", views.RetiredView.as_view(), name="home"),
    path("directory/<slug:slug>/ask/", views.RetiredView.as_view(), name="ask_to_join"),
    path("schools/<slug:slug>/confirm/",
         views.RetiredView.as_view(to="parents:school"), name="confirm"),
    path("pay/method/", RedirectView.as_view(pattern_name="parents:pay"), name="method"),
    path("pay/transfer/", RedirectView.as_view(pattern_name="parents:pay"), name="transfer"),
    path("pay/<slug:slug>/", views.RetiredView.as_view(to="parents:school"), name="fees"),
]
