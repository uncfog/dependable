"""All of /founding/ is in seo.PRIVATE_PATHS: the form is only the waitlist now."""

from django.urls import path

from . import views

app_name = "founding"

urlpatterns = [
    path("", views.ApplyView.as_view(), name="apply"),
    path("quote/<str:token>/", views.QuoteView.as_view(), name="quote"),
    path("telegram/", views.TelegramWebhookView.as_view(), name="telegram"),
    path("go-live/", views.GoLiveView.as_view(), name="go_live"),
    path("go-live/pass/", views.ChoosePassView.as_view(), name="choose_pass"),
    path("checkout/tier-<int:tier>/", views.CheckoutView.as_view(), name="checkout"),
    path("agreement/", views.AgreementView.as_view(), name="agreement"),
]
