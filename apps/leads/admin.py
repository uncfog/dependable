from django.contrib import admin

from .models import ChatEnquiry, HeardAbout, PollResponse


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
