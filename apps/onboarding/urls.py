from django.urls import path

from . import help_views, views

app_name = "onboarding"

urlpatterns = [
    path("", views.IndexView.as_view(), name="index"),
    path("template/", views.TemplateDownloadView.as_view(), name="template"),
    path("<int:pk>/", views.BatchDetailView.as_view(), name="detail"),
    path("<int:pk>/commit/", views.CommitView.as_view(), name="commit"),
    path("<int:pk>/undo/", views.UndoView.as_view(), name="undo"),
    path("<int:pk>/discard/", views.DiscardView.as_view(), name="discard"),
    path("rows/<int:pk>/decide/", views.DecideView.as_view(), name="decide"),
    path("snap/", help_views.SnapView.as_view(), name="snap"),
    path("help/", help_views.AssistView.as_view(), name="assist"),
    path("sent/<int:pk>/", help_views.HelpDetailView.as_view(), name="help_detail"),
    path("sent/<int:pk>/progress/", help_views.HelpProgressView.as_view(), name="help_progress"),
    path("sent/<int:pk>/review/", help_views.HelpReviewView.as_view(), name="help_review"),
    path("sent/<int:pk>/retry/", help_views.HelpRetryView.as_view(), name="help_retry"),
    path("sent/<int:pk>/close/", help_views.HelpCancelView.as_view(), name="help_close"),
    path("sent/files/<int:pk>/", help_views.HelpFileView.as_view(), name="help_file"),
]
