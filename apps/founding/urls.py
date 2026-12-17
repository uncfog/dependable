"""/founding/ is public; /founding/thanks/ and /founding/telegram/ are in seo.PRIVATE_PATHS."""

from django.urls import path

from . import views

app_name = "founding"

urlpatterns = [
    path("", views.ApplyView.as_view(), name="apply"),
    path("thanks/<uuid:public_id>/", views.ThanksView.as_view(), name="thanks"),
    path("telegram/", views.TelegramWebhookView.as_view(), name="telegram"),
]
