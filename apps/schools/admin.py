from collections import Counter

from django.contrib import admin, messages
from django.db import transaction
from django.utils import timezone
from django.utils.html import format_html

from apps.core.admin import TenantScopedAdminMixin

from . import billing, teardown
from .models import Branch, PlanOrder, PlanPrice, PlanPriceChange, School, SchoolModule, SchoolStatus

_STATUS_COLOURS = {
    SchoolStatus.ACTIVE: "#1B6B4F",
    SchoolStatus.TRIALING: "#12203A",
    SchoolStatus.PAST_DUE: "#8A5A00",
    SchoolStatus.SUSPENDED: "#B42318",
    SchoolStatus.CANCELLED: "#566074",
}


class BranchInline(admin.TabularInline):
    model = Branch
    extra = 0
    fields = ("name", "city", "state", "head", "is_active")
    autocomplete_fields = ("head",)
    show_change_link = True


@admin.register(School)
class SchoolAdmin(TenantScopedAdminMixin):
    tenant_school_field = "id"
    tenant_branch_field = None

    list_display = ("name", "plan", "status_badge", "passes_on", "branch_count", "user_count", "created_at")
    list_filter = ("plan", "status", "passes_on")
    search_fields = ("name", "slug", "contact_email")
    prepopulated_fields = {"slug": ("name",)}
    readonly_fields = ("created_at", "updated_at")
    inlines = [BranchInline]
    fieldsets = (
        (None, {"fields": ("name", "slug")}),
        ("Subscription", {"fields": ("plan", "status", "passes_on", "paid_until")}),
        ("Contact", {"fields": ("contact_email", "contact_phone")}),
        ("Where parents pay", {
            "fields": ("bank_name", "bank_account_number", "bank_account_name", "bank_verified_at"),
            "description": "Set the verified time only once you have checked the account "
            "is the school's. Until then the school is not listed in the parent app.",
        }),
        ("Audit", {"fields": ("created_at", "updated_at"), "classes": ("collapse",)}),
    )

    @admin.display(description="Status", ordering="status")
    def save_model(self, request, obj, form, change):
        """Flipping "passes and lock" here does what the school screen's switch
        does: off unlocks the school now, on locks it if it has a pass to pick."""
        super().save_model(request, obj, form, change)
        if change and "passes_on" in form.changed_data:
            from apps.founding.golive import set_passes

            set_passes(obj, obj.passes_on)

    def status_badge(self, obj):
        return format_html(
            '<span style="background:{}1a;color:{};padding:2px 8px;'
            'border-radius:8px;font-weight:600;font-size:12px">{}</span>',
            _STATUS_COLOURS.get(obj.status, "#566074"),
            _STATUS_COLOURS.get(obj.status, "#566074"),
            obj.get_status_display(),
        )

    @admin.display(description="Branches")
    def branch_count(self, obj):
        return obj.branches.count()

    @admin.display(description="Users")
    def user_count(self, obj):
        return obj.users.count()

    # -- deletion ----------------------------------------------------------
    #
    # Deleting a school is closing a tenant, and the four PROTECT foreign keys
    # in this codebase made that impossible from here: Django's delete view met
    # the first one, listed the protected rows, and offered no button. The way
    # through was to empty the payments by hand, then the students, then the
    # classes, one changelist at a time.
    #
    # So the question is asked once and the whole school goes. The PROTECTs stay
    # exactly as they are on the models, where they guard the everyday case of
    # somebody tidying one class; apps/schools/teardown.py explains why that is
    # the right place for them and this is the right place for the exception.

    def get_deleted_objects(self, objs, request):
        """Counts and one button, instead of a refusal and a list.

        The stock implementation walks the graph and puts every PROTECTed row in
        ``protected``, which is what makes the template hide the confirm button.
        Nothing is protected *from this operation* -- the teardown removes those
        rows deliberately, in the order the database asks for -- so ``protected``
        comes back empty and the page can be confirmed.

        ``perms_needed`` is still computed the way Django computes it. A staff
        account that may not delete payments must not acquire that power by
        going through a school, and dropping the check to simplify this would
        have been a quiet privilege escalation.
        """
        counts: dict[str, int] = {}
        perms_needed: set[str] = set()

        for school in objs:
            for label, count in teardown.summarise(school):
                counts[label] = counts.get(label, 0) + count

        for relation, model in teardown.countable_relations():
            opts = model._meta
            if request.user.has_perm(f"{opts.app_label}.delete_{opts.model_name}"):
                continue
            if any(
                model._base_manager.filter(
                    **{relation.field.name: school}
                ).exists()
                for school in objs
            ):
                perms_needed.add(str(opts.verbose_name))

        return [str(school) for school in objs], counts, perms_needed, []

    def delete_model(self, request, obj):
        removed = teardown.remove(obj)
        # Said out loud, because the admin's own "was deleted successfully"
        # names only the school. Whoever closes a tenant should be able to see
        # from the message log what went with it.
        self.message_user(request, teardown.describe(removed))

    def delete_queryset(self, request, queryset):
        # One transaction across the whole selection, for the same reason a
        # single teardown is atomic: three schools closed and the fourth refused
        # is the state hardest to reason about afterwards.
        removed: Counter = Counter()
        with transaction.atomic():
            # Resolved to a list first: the rows are about to be deleted from
            # under the queryset that found them.
            for school in list(queryset):
                removed.update(teardown.remove(school))
        self.message_user(request, teardown.describe(removed))


@admin.register(Branch)
class BranchAdmin(TenantScopedAdminMixin):
    tenant_branch_field = "id"

    list_display = ("name", "school", "city", "state", "head", "is_active")
    list_filter = ("is_active", "school", "state")
    search_fields = ("name", "city", "state", "address", "school__name")
    autocomplete_fields = ("school", "head")
    readonly_fields = ("created_at", "updated_at")
    fieldsets = (
        (None, {"fields": ("school", "name", "is_active")}),
        ("Location", {"fields": ("city", "state", "address")}),
        ("Leadership", {"fields": ("head",)}),
        ("Audit", {"fields": ("created_at", "updated_at"), "classes": ("collapse",)}),
    )


@admin.register(SchoolModule)
class SchoolModuleAdmin(TenantScopedAdminMixin):
    """The stored module decisions, for support and for reading history.

    The screen a human uses is ``/platform/schools/<id>/`` -- it explains what each
    module is, refuses a key the registry does not know, and says what switching
    one off does. This exists for the questions the admin is good at: when did this
    change, and who changed it.

    ``key`` is a free-text choice field here on purpose. The registry in
    ``apps.core.modules`` is the authority on which keys exist, and a row carrying
    one it does not recognise is ignored by every reader rather than obeyed -- so a
    typo here is inert rather than dangerous.
    """

    tenant_school_field = "school_id"
    tenant_branch_field = None

    list_display = ("school", "key", "enabled", "changed_by", "updated_at")
    list_filter = ("key", "enabled")
    search_fields = ("school__name", "key")
    autocomplete_fields = ("school", "changed_by")
    readonly_fields = ("created_at", "updated_at")


@admin.register(PlanOrder)
class PlanOrderAdmin(admin.ModelAdmin):
    """Where the platform owner confirms a bank transfer and switches the plan.

    A school cannot move itself onto a paid plan. Its order waits here until the
    money has arrived, and the only way to change the plan is the action below.
    Status and the plan itself are read-only, so the action is the only path.
    """

    list_display = (
        "reference",
        "school",
        "plan",
        "amount_naira",
        "amount_received_naira",
        "status",
        "transfer_reported_at",
        "paid_at",
    )
    list_filter = ("status", "plan")
    search_fields = ("reference", "school__name")
    readonly_fields = (
        "reference",
        "school",
        "plan",
        "amount_naira",
        "status",
        "transfer_reported_at",
        "paid_at",
        "created_at",
        "updated_at",
    )
    actions = ("mark_paid_and_activate",)

    def get_queryset(self, request):
        return PlanOrder.all_objects.select_related("school")

    def has_add_permission(self, request):
        return False

    def get_readonly_fields(self, request, obj=None):
        # The amount received is the one thing typed here, and only while the order
        # is open: it is what the confirm action checks against the amount due.
        if obj is not None and obj.status in billing.OPEN_STATUSES:
            return self.readonly_fields
        return self.readonly_fields + ("amount_received_naira",)

    @admin.action(description="Confirm payment and switch the school to this plan")
    def mark_paid_and_activate(self, request, queryset):
        # The same function the Plans & billing screen uses. A bulk action has no
        # amount box, so it uses the amount received saved on each order first.
        results = [
            (order, billing.confirm_order(order, order.amount_received_naira))
            for order in queryset
        ]
        switched = sum(1 for _, r in results if r is billing.ConfirmResult.CONFIRMED)
        self.message_user(request, f"{switched} school(s) switched to the plan they paid for.")
        held = [
            order.reference for order, r in results
            if r in (billing.ConfirmResult.NO_AMOUNT, billing.ConfirmResult.SHORT)
        ]
        if held:
            self.message_user(
                request,
                "Not confirmed, because no amount received is saved on the order or it "
                f"is less than the amount due: {', '.join(held)}.",
                level=messages.WARNING,
            )



@admin.register(PlanPrice)
class PlanPriceAdmin(admin.ModelAdmin):
    """Read-only here: prices are changed on Plans & billing, which logs every change."""

    list_display = ("plan", "price_naira", "students_label", "max_students", "updated_by", "updated_at")
    readonly_fields = list_display

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PlanPriceChange)
class PlanPriceChangeAdmin(admin.ModelAdmin):
    list_display = ("plan", "summary", "changed_by", "changed_at")
    readonly_fields = list_display

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
