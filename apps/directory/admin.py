from django.contrib import admin
from django.db.models import Count

from .models import DirectoryInterest, DirectorySchool


@admin.register(DirectorySchool)
class DirectorySchoolAdmin(admin.ModelAdmin):
    list_display = ("name", "town", "state", "source", "source_date", "school", "asks")
    list_filter = ("state", "source")
    search_fields = ("name", "town", "state")
    autocomplete_fields = ("school",)
    readonly_fields = ("created_at",)

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_asks=Count("interests"))

    @admin.display(description="Asked to join", ordering="_asks")
    def asks(self, obj):
        return obj._asks


@admin.register(DirectoryInterest)
class DirectoryInterestAdmin(admin.ModelAdmin):
    list_display = ("created_at", "school")
    list_select_related = ("school",)
    readonly_fields = ("school", "created_at")
