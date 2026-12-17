"""/founding/ is public; /founding/quote/ and /founding/telegram/ are in seo.PRIVATE_PATHS."""

from django.urls import path

from . import views

app_name = "founding"

urlpatterns = [
    path("", views.ApplyView.as_view(), name="apply"),
    path("quote/<str:token>/", views.QuoteView.as_view(), name="quote"),
    path("telegram/", views.TelegramWebhookView.as_view(), name="telegram"),
]
