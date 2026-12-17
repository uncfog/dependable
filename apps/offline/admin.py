from django.contrib import admin

from .models import SyncAction, SyncConflict


@admin.register(SyncAction)
class SyncActionAdmin(admin.ModelAdmin):
    list_display = ("created_at", "school", "user", "kind", "status", "attempts", "message")
    list_filter = ("status", "kind")
    readonly_fields = [f.name for f in SyncAction._meta.fields]

    def has_add_permission(self, request):
        return False


@admin.register(SyncConflict)
class SyncConflictAdmin(admin.ModelAdmin):
    list_display = ("created_at", "school", "kind", "target_label", "field", "kept", "reviewed_at")
    list_filter = ("kind", "kept")
