from django import forms
from django.contrib import admin, messages
from django.template.response import TemplateResponse
from django.utils import timezone

from .approval import ApprovalError, approve
from .matching import mark_slot_paid, record_alert
from .models import (
    AlertStatus, BankAlert, EventKind, FoundingEvent, GoLive, GoLiveStatus, PioneerApplication, PioneerSettings,
    PricingTier, Status,
)
from .places import places_left
from .services import expire_stale_quotes, extend_quote


class NoteForm(forms.Form):
    note = forms.CharField(
        label="Note", required=False, widget=forms.Textarea(attrs={"rows": 3, "cols": 60}),
        help_text="Saved on each application with the date, e.g. how they paid or why.",
    )


class ApproveForm(NoteForm):
    email = forms.EmailField(
        label="Email for their first admin", required=False,
        help_text="Leave blank to use the email on the application. They get the welcome email and a link to choose a password.",
    )


def _with_note(title: str, verb: str, form_class=NoteForm, one_at_a_time=False):
    """An admin action that asks for a note first, then calls ``verb(request, app, data)``.

    ``verb`` returns False to skip an application, or a string to report why.
    """

    def decorator(apply):
        def action(modeladmin, request, queryset):
            if one_at_a_time and queryset.count() != 1:
                modeladmin.message_user(request, f"{title}: choose one application at a time.", messages.WARNING)
                return None
            if request.POST.get("confirm"):
                form = form_class(request.POST)
                if form.is_valid():
                    done = 0
                    for app in queryset:
                        result = apply(request, app, form.cleaned_data)
                        if isinstance(result, str):
                            modeladmin.message_user(request, result, messages.ERROR)
                        elif result is not False:
                            done += 1
                    modeladmin.message_user(
                        request, f"{verb}: {done} application(s). Places left: {places_left()}.",
                        messages.SUCCESS if done else messages.WARNING,
                    )
                    return None
            else:
                form = form_class()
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
def mark_paid(request, app, data):
    if app.status not in (Status.QUOTED, Status.EXPIRED, Status.WAITING, Status.NEW):
        return f"{app.school_name} is {app.get_status_display().lower()}: not marked paid."
    from django.db import transaction

    with transaction.atomic():
        if not mark_slot_paid(app, _line("Slot paid, marked by hand", data["note"])):
            return f"No Founding School Cohort place left: {app.school_name} is on the waiting list. Refund due."


@_with_note("Approve (creates the school and its first admin)", "Approved", ApproveForm, one_at_a_time=True)
def approve_application(request, app, data):
    try:
        result = approve(app.pk, email=data.get("email") or "", note=data["note"].strip())
    except ApprovalError as error:
        return str(error)
    if not result.emailed:
        messages.warning(
            request,
            f"{result.school.name} was created, but the welcome email didn't send (check PUBLIC_BASE_URL and mail). "
            f"They can use \"Forgot password\" with {result.owner.email}.",
        )


@_with_note("Decline", "Declined")
def decline(request, app, data):
    if app.status in (Status.APPROVED, Status.ONBOARDED, Status.DECLINED):
        return f"{app.school_name} is {app.get_status_display().lower()}: not declined."
    paid = app.status == Status.SLOT_PAID
    app.status = Status.DECLINED
    app.add_note(_line("Declined" + (" (slot fee to refund)" if paid else ""), data["note"]))
    app.save(update_fields=["status", "admin_note"])


@_with_note("Extend quote by another validity period", "Extended")
def extend(request, app, data):
    if app.status not in (Status.QUOTED, Status.EXPIRED):
        return f"{app.school_name} is {app.get_status_display().lower()}: nothing to extend."
    extend_quote(app)
    app.add_note(_line(f"Quote extended to {app.quote_valid_until:%Y-%m-%d}", data["note"]))
    app.save(update_fields=["status", "quote_valid_until", "admin_note"])


@_with_note("Mark slot fee refunded", "Marked refunded")
def mark_refunded(request, app, data):
    if app.refunded_at or app.slot_paid_at is None:
        return f"{app.school_name}: no slot fee to refund."
    app.refunded_at = timezone.now()
    app.add_note(_line("Slot fee refunded", data["note"]))
    app.save(update_fields=["refunded_at", "admin_note"])


@admin.register(PioneerApplication)
class PioneerApplicationAdmin(admin.ModelAdmin):
    list_display = (
        "school_name", "location", "contact_name", "phone", "number_of_students",
        "tier", "term_price", "slot_fee", "status", "quote_valid_until", "school", "created_at",
    )
    list_filter = ("status", "tier", "state", "how_they_collect_fees", "created_at")
    search_fields = ("school_name", "location", "city", "contact_name", "phone", "email", "paying_account_name")
    date_hierarchy = "created_at"
    readonly_fields = (
        "public_id", "expected_fees_collected_per_term", "school", "created_at",
        "slot_paid_at", "approved_at", "onboarded_at", "refunded_at",
    )
    actions = [mark_paid, approve_application, decline, extend, mark_refunded]

    def has_add_permission(self, request):
        # Applications come from the public form only.
        return False

    def changelist_view(self, request, extra_context=None):
        expire_stale_quotes()
        extra_context = {**(extra_context or {}), "subtitle": f"Founding School Cohort places left: {places_left()}"}
        return super().changelist_view(request, extra_context)


@admin.register(PricingTier)
class PricingTierAdmin(admin.ModelAdmin):
    """The price table. Changes apply to the next quote; quotes already given keep their price."""

    list_display = ("number", "label", "fees_from", "term_price", "slot_fee")
    list_editable = ("label", "fees_from", "term_price", "slot_fee")
    ordering = ("fees_from",)


@admin.register(PioneerSettings)
class PioneerSettingsAdmin(admin.ModelAdmin):
    fieldsets = (
        ("Places and quotes", {"fields": ("total_places", "quote_valid_days", "price_hold_terms", "increase_cap_percent")}),
        ("This group", {"fields": ("cohort_closes_on", "next_cohort_opens_on")}),
        ("Passes", {"fields": (
            "founding_discount_percent", "first_term_ends_on", "second_term_ends_on", "third_term_ends_on",
        )}),
        ("Where go-live payments are paid", {"fields": ("bank_name", "account_number", "account_name")}),
        ("Contact", {"fields": ("whatsapp_number", "support_whatsapp_number", "support_email", "live_chat_url", "telegram_chat_id")}),
    )

    def has_add_permission(self, request):
        return not PioneerSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        from django.shortcuts import redirect
        from django.urls import reverse

        obj = PioneerSettings.load()
        return redirect(reverse("admin:founding_pioneersettings_change", args=[obj.pk]))


class BankAlertAddForm(forms.ModelForm):
    class Meta:
        model = BankAlert
        fields = ["raw_text"]
        help_texts = {"raw_text": "Paste the whole alert. It is read and matched when you save."}


@admin.register(BankAlert)
class BankAlertAdmin(admin.ModelAdmin):
    list_display = (
        "created_at", "amount", "sender_name", "occurred_at", "status", "best_score", "application", "go_live",
    )
    list_filter = ("status", "created_at")
    search_fields = ("sender_name", "raw_text", "application__school_name")
    autocomplete_fields = ("application",)
    raw_id_fields = ("go_live",)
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
        subtitle = f"Form views: {views} · Submissions: {submits} · Conversion: {rate} · Pricing views: {pricing}"
        setup = {k: queryset.filter(kind=k).count() for k in (
            EventKind.SETUP_STARTED, EventKind.IMPORT_DONE, EventKind.GO_LIVE_VIEWED,
            EventKind.DEPOSIT_PAID, EventKind.WAITLIST_JOINED,
        )}
        if any(setup.values()):
            subtitle += " · " + " · ".join(f"{EventKind(k).label}: {n}" for k, n in setup.items())
        response.context_data["subtitle"] = subtitle
        return response


@_with_note("Confirm go-live (they paid)", "Confirmed go-live")
def confirm_go_live(request, go_live, data):
    from .golive import make_live

    if go_live.status not in (GoLiveStatus.SETUP, GoLiveStatus.WAITING, GoLiveStatus.LAPSED):
        return f"{go_live.school.name} is {go_live.get_status_display().lower()}: not changed."
    done = make_live(go_live.pk, _line("Paid, confirmed by hand", data["note"]))
    if done.status != GoLiveStatus.LIVE:
        return f"No Founding School Cohort place left: {go_live.school.name} stays in setup. Refund due."


@_with_note("Mark refunded", "Marked refunded")
def refund_go_live(request, go_live, data):
    from django.utils import timezone

    if go_live.status not in (GoLiveStatus.NO_PLACE, GoLiveStatus.SETUP, GoLiveStatus.WAITING):
        return f"{go_live.school.name} is {go_live.get_status_display().lower()}: not changed."
    go_live.status = GoLiveStatus.REFUNDED
    go_live.refunded_at = timezone.now()
    go_live.add_note(_line("Refunded", data["note"]))
    go_live.save()


@admin.register(GoLive)
class GoLiveAdmin(admin.ModelAdmin):
    """Schools that started setup themselves. A clear payment makes them live by
    itself; use Confirm go-live only for a payment the matcher wasn't sure of."""

    list_display = (
        "school", "status", "students", "fees_per_term", "tier", "pass_kind", "amount_due", "price_valid_until",
        "agreed_at", "first_import_at", "live_at", "created_at",
    )
    list_filter = ("status", "tier", "created_at")
    search_fields = ("school__name",)
    readonly_fields = (
        "school", "agreed_at", "first_import_at", "students", "fees_per_term", "tier", "term_price", "slot_fee",
        "pass_kind", "full_price", "amount_due", "founding_until",
        "priced_at", "price_valid_until", "price_hold_terms", "increase_cap_percent",
        "paid_at", "live_at", "refunded_at", "created_at",
    )
    fields = readonly_fields[:1] + ("status",) + readonly_fields[1:] + ("admin_note",)
    actions = [confirm_go_live, refund_go_live]

    def has_add_permission(self, request):
        return False
