"""The team's list of records sent to be typed in (/platform/records/)."""

from django.urls import path

from . import platform_views

app_name = "records_help"

urlpatterns = [
    path("", platform_views.RequestListView.as_view(), name="list"),
    path("<int:pk>/", platform_views.RequestDetailView.as_view(), name="detail"),
    path("files/<int:pk>/", platform_views.RequestFileView.as_view(), name="file"),
]
