from django import forms
from django.contrib import admin, messages
from django.template.response import TemplateResponse
from django.utils import timezone

from .matching import mark_slot_paid, record_alert
from .models import AlertStatus, BankAlert, EventKind, FoundingApplication, FoundingEvent, Status
from .places import places_left


class NoteForm(forms.Form):
    note = forms.CharField(
        label="Note", required=False, widget=forms.Textarea(attrs={"rows": 3, "cols": 60}),
        help_text="Saved on each application with the date, e.g. how they paid or why.",
    )


def _with_note(title: str, verb: str):
    """An admin action that asks for a note first, then calls ``verb(app, note)``."""

    def decorator(apply):
        def action(modeladmin, request, queryset):
            if request.POST.get("confirm"):
                form = NoteForm(request.POST)
                if form.is_valid():
                    done = sum(1 for app in queryset if apply(app, form.cleaned_data["note"].strip()) is not False)
                    modeladmin.message_user(
                        request, f"{verb}: {done} application(s). Places left: {places_left()}.", messages.SUCCESS,
                    )
                    return None
            else:
                form = NoteForm()
            return TemplateResponse(request, "admin/founding/note_action.html", {
                **modeladmin.admin_site.each_context(request),
                "title": title,
                "queryset": queryset,
                "form": form,
                "action": request.POST.get("action"),
                "opts": modeladmin.model._meta,
                "action_checkbox_name": admin.helpers.ACTION_CHECKBOX_NAME,
            })

        action.short_description = title
        action.__name__ = apply.__name__
        return action

    return decorator


def _line(prefix: str, note: str) -> str:
    return f"{prefix}{': ' + note if note else ''} (by admin)"


@_with_note("Mark slot paid", "Marked slot paid")
def mark_paid(app, note):
    if app.status in (Status.SLOT_PAID, Status.ONBOARDED):
        return False
    mark_slot_paid(app, _line("Slot paid, marked by hand", note))


@_with_note("Mark refunded (returns the place)", "Marked refunded")
def mark_refunded(app, note):
    if app.status == Status.REFUNDED:
        return False
    app.status = Status.REFUNDED
    app.refunded_at = timezone.now()
    app.add_note(_line("Slot fee refunded", note))
    app.save(update_fields=["status", "refunded_at", "admin_note"])


@_with_note("Mark onboarded", "Marked onboarded")
def mark_onboarded(app, note):
    if app.status == Status.ONBOARDED:
        return False
    app.status = Status.ONBOARDED
    app.onboarded_at = timezone.now()
    app.add_note(_line("Onboarded", note))
    app.save(update_fields=["status", "onboarded_at", "admin_note"])


@admin.register(FoundingApplication)
class FoundingApplicationAdmin(admin.ModelAdmin):
    list_display = (
        "school_name", "area", "contact_name", "role", "whatsapp", "students",
        "tier", "quote_price", "quote_slot_fee", "status", "waitlist", "quote_expires_at", "created_at",
    )
    list_filter = (
        "status", "waitlist", "tier", "role", "start_term", "parents_pay", "recorded_how",
        "can_do_setup_call", "has_alert_email_access", "created_at",
    )
    search_fields = (
        "school_name", "area", "contact_name", "whatsapp", "email", "paying_account_name",
    )
    date_hierarchy = "created_at"
    readonly_fields = ("public_id", "created_at", "slot_paid_at", "refunded_at", "onboarded_at")
    actions = [mark_paid, mark_refunded, mark_onboarded]

    def changelist_view(self, request, extra_context=None):
        extra_context = {**(extra_context or {}), "subtitle": f"Founding places left: {places_left()}"}
        return super().changelist_view(request, extra_context)


class BankAlertAddForm(forms.ModelForm):
    class Meta:
        model = BankAlert
        fields = ["raw_text"]
        help_texts = {"raw_text": "Paste the whole alert. It is read and matched when you save."}


@admin.register(BankAlert)
class BankAlertAdmin(admin.ModelAdmin):
    list_display = ("created_at", "amount", "sender_name", "occurred_at", "status", "best_score", "application")
    list_filter = ("status", "created_at")
    search_fields = ("sender_name", "raw_text", "application__school_name")
    autocomplete_fields = ("application",)
    readonly_fields = ("fingerprint", "amount", "sender_name", "occurred_at", "has_time", "best_score", "created_at")

    def get_form(self, request, obj=None, **kwargs):
        if obj is None:
            kwargs["form"] = BankAlertAddForm
        return super().get_form(request, obj, **kwargs)

    def get_fields(self, request, obj=None):
        if obj is None:
            return ["raw_text"]
        return super().get_fields(request, obj)

    def get_readonly_fields(self, request, obj=None):
        return () if obj is None else self.readonly_fields + ("raw_text",)

    def save_model(self, request, obj, form, change):
        if change:
            return super().save_model(request, obj, form, change)
        alert, created = record_alert(form.cleaned_data["raw_text"])
        obj.pk = alert.pk
        if not created:
            self.message_user(request, "That alert was already recorded, so it wasn't counted again.", messages.WARNING)
        elif alert.status == AlertStatus.UNREADABLE:
            self.message_user(request, "Couldn't read an amount, sender and date from that alert.", messages.WARNING)
        else:
            self.message_user(request, f"Read and matched: {alert.get_status_display()}.")

    def response_add(self, request, obj, post_url_continue=None):
        from django.shortcuts import redirect
        from django.urls import reverse

        return redirect(reverse("admin:founding_bankalert_change", args=[obj.pk]))


@admin.register(FoundingEvent)
class FoundingEventAdmin(admin.ModelAdmin):
    """Counts of form views and submissions. Filter by date to see a period."""

    list_display = ("kind", "created_at")
    list_filter = ("kind", "created_at")
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        response = super().changelist_view(request, extra_context)
        try:
            queryset = response.context_data["cl"].queryset
        except (AttributeError, KeyError):
            return response
        views = queryset.filter(kind=EventKind.FORM_VIEW).count()
        submits = queryset.filter(kind=EventKind.SUBMIT).count()
        pricing = queryset.filter(kind=EventKind.PRICING_VIEW).count()
        rate = f"{submits / views:.0%}" if views else "n/a"
        response.context_data["subtitle"] = (
            f"Form views: {views} · Submissions: {submits} · Conversion: {rate} · Pricing views: {pricing}"
        )
        return response
