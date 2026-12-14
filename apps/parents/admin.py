from django.contrib import admin

from .models import ParentAccount, ParentAppSettings, ParentLink, ParentPayment, PayCode


@admin.register(ParentAccount)
class ParentAccountAdmin(admin.ModelAdmin):
    list_display = ("phone", "name", "last_signed_in_at", "is_active")
    search_fields = ("phone", "name")


@admin.register(ParentLink)
class ParentLinkAdmin(admin.ModelAdmin):
    list_display = ("parent", "student", "school", "how", "created_at", "ended_at")
    list_filter = ("how",)
    raw_id_fields = ("parent", "student", "school")


@admin.register(PayCode)
class PayCodeAdmin(admin.ModelAdmin):
    list_display = ("code", "student", "created_at")
    search_fields = ("code",)
    raw_id_fields = ("student",)


@admin.register(ParentPayment)
class ParentPaymentAdmin(admin.ModelAdmin):
    list_display = ("reference", "school", "payer_name", "amount", "created_at")
    search_fields = ("reference", "payer_name", "payer_phone")
    raw_id_fields = ("school", "parent", "payments")


admin.site.register(ParentAppSettings)
