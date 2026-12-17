"""/office/ is the workspace; /offline/ holds its calls and the review page.
Both are in seo.PRIVATE_PATHS."""

from django.urls import path

from . import views

app_name = "offline"

urlpatterns = [
    path("api/snapshot/", views.SnapshotView.as_view(), name="snapshot"),
    path("api/sync/", views.SyncView.as_view(), name="sync"),
    path("conflicts/", views.ConflictListView.as_view(), name="conflicts"),
]
