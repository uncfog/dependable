from django.contrib import admin

from .models import FoundingApplication


@admin.register(FoundingApplication)
class FoundingApplicationAdmin(admin.ModelAdmin):
    list_display = (
        "school_name", "area", "contact_name", "role", "whatsapp", "students",
        "tier", "quote_price", "quote_slot_fee", "status", "quote_expires_at", "created_at",
    )
    list_filter = (
        "status", "tier", "role", "start_term", "parents_pay", "recorded_how",
        "can_do_setup_call", "has_alert_email_access", "created_at",
    )
    search_fields = (
        "school_name", "area", "contact_name", "whatsapp", "email", "paying_account_name",
    )
    date_hierarchy = "created_at"
    readonly_fields = ("public_id", "created_at")
