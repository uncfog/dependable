from django.contrib import admin

from apps.core.admin import TenantScopedAdminMixin

from .models import (
    ClassResult,
    GradeBand,
    ResultSettings,
    Score,
    ScoreGroup,
    ScoreUpload,
    StudentReport,
    TeachingAssignment,
)


@admin.register(ResultSettings)
class ResultSettingsAdmin(TenantScopedAdminMixin):
    list_display = ("school", "remark_style", "hold_for_fees", "hold_allowance")
    search_fields = ("school__name",)


@admin.register(ScoreGroup)
class ScoreGroupAdmin(TenantScopedAdminMixin):
    list_display = ("name", "school", "is_default", "order")
    search_fields = ("name", "school__name")


@admin.register(GradeBand)
class GradeBandAdmin(TenantScopedAdminMixin):
    list_display = ("school", "minimum", "remark", "letter")


@admin.register(ClassResult)
class ClassResultAdmin(TenantScopedAdminMixin):
    list_display = ("school_class", "term", "status", "published_at")
    list_filter = ("status",)


@admin.register(Score)
class ScoreAdmin(TenantScopedAdminMixin):
    list_display = ("student", "subject", "term", "marks")
    raw_id_fields = ("student", "subject", "term")


@admin.register(StudentReport)
class StudentReportAdmin(TenantScopedAdminMixin):
    list_display = ("student", "term", "days_present")
    raw_id_fields = ("student", "term")


@admin.register(TeachingAssignment)
class TeachingAssignmentAdmin(TenantScopedAdminMixin):
    list_display = ("teacher", "school_class", "subject")


@admin.register(ScoreUpload)
class ScoreUploadAdmin(TenantScopedAdminMixin):
    list_display = ("school_class", "subject", "term", "kind", "status", "created_at")
    list_filter = ("kind", "status")
