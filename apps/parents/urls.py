"""The parents' own pages, at /parents/. No staff sign-in; see views.py."""

from django.urls import path

from . import views

app_name = "parents"

urlpatterns = [
    path("", views.StartView.as_view(), name="start"),
    path("sign-in/", views.SignInView.as_view(), name="signin"),
    path("sign-out/", views.SignOutView.as_view(), name="signout"),
    path("schools/", views.FindSchoolView.as_view(), name="find_school"),
    path("directory/<slug:slug>/ask/", views.AskToJoinView.as_view(), name="ask_to_join"),
    path("schools/<slug:slug>/", views.FindChildView.as_view(), name="find_child"),
    path("schools/<slug:slug>/confirm/", views.ConfirmChildView.as_view(), name="confirm"),
    path("home/", views.HomeView.as_view(), name="home"),
    path("pay/method/", views.MethodView.as_view(), name="method"),
    path("pay/transfer/", views.TransferView.as_view(), name="transfer"),
    path("pay/<slug:slug>/", views.FeesView.as_view(), name="fees"),
    path("receipts/<str:reference>/", views.ReceiptView.as_view(), name="receipt"),
    path("code/", views.PayCodeView.as_view(), name="paycode"),
]
