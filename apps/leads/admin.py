from django.contrib import admin

from .models import ChatEnquiry, HeardAbout, PollResponse, SchoolLead


@admin.register(ChatEnquiry)
class ChatEnquiryAdmin(admin.ModelAdmin):
    list_display = ("created_at", "who", "school", "need", "reach_by", "contact", "handled_at")
    list_filter = ("who", "need", "reach_by")
    search_fields = ("school", "contact", "question")


@admin.register(PollResponse)
class PollResponseAdmin(admin.ModelAdmin):
    list_display = ("created_at", "who", "reason", "comment")
    list_filter = ("who", "reason")


@admin.register(HeardAbout)
class HeardAboutAdmin(admin.ModelAdmin):
    list_display = ("created_at", "source")
    list_filter = ("source",)


@admin.register(SchoolLead)
class SchoolLeadAdmin(admin.ModelAdmin):
    list_display = ("created_at", "school_name", "contact_name", "phone", "heard_from", "handled_at")
    list_filter = ("heard_from",)
    search_fields = ("school_name", "contact_name", "phone")
