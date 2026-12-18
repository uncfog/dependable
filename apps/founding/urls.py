"""/founding/ is public; quote, telegram, go-live and agreement are in seo.PRIVATE_PATHS."""

from django.urls import path

from . import views

app_name = "founding"

urlpatterns = [
    path("", views.ApplyView.as_view(), name="apply"),
    path("quote/<str:token>/", views.QuoteView.as_view(), name="quote"),
    path("telegram/", views.TelegramWebhookView.as_view(), name="telegram"),
    path("go-live/", views.GoLiveView.as_view(), name="go_live"),
    path("agreement/", views.AgreementView.as_view(), name="agreement"),
]
