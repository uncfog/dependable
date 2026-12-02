from django.urls import path

from . import views

app_name = "students"

urlpatterns = [
    path("", views.StudentListView.as_view(), name="student_list"),
    path("new/", views.StudentCreateView.as_view(), name="student_create"),
    # Before the <int:pk> patterns, so "import" is never read as a student id.
    path("import/", views.StudentImportView.as_view(), name="student_import"),
    path(
        "import/template.xlsx",
        views.StudentImportTemplateView.as_view(),
        name="student_import_template",
    ),
    path(
        "import/review/",
        views.StudentImportReviewView.as_view(),
        name="student_import_review",
    ),
    path("find/", views.StudentFindView.as_view(), name="find"),
    path("promote/", views.PromoteClassView.as_view(), name="promote"),
    path("promote/<int:pk>/undo/", views.PromotionUndoView.as_view(), name="promote_undo"),
    path("<int:pk>/", views.StudentDetailView.as_view(), name="student_detail"),
    path("<int:pk>/edit/", views.StudentUpdateView.as_view(), name="student_update"),
    path("<int:pk>/remove/", views.StudentRemoveView.as_view(), name="student_remove"),
]
