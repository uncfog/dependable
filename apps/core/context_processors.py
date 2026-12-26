"""Template context shared by every page in the shell."""

from __future__ import annotations

from django.apps import apps as django_apps
from django.urls import reverse

from .modules import enabled_for_user
from .navigation import home_url_name, nav_for, tab_context
from .permissions import capabilities_of
from .roles import Role, scope_for


def _capability_strings(user) -> set[str]:
    """Every capability this account holds, as plain strings.

    Mostly the static role table, minus anything belonging to a module the school
    does not have -- ``capabilities_of`` takes care of that, so the sidebar and
    the views close together rather than one of them offering what the other
    refuses.

    Admissions adds the one grant that is not a property of the role at all --
    whether a bursar may see the applicant pipeline is the *school's* decision --
    so it is asked for its answer rather than having its rule restated here.
    Resolved through the app registry, the same guard the bursar dashboard uses
    for payments: the shell has to render whether or not the add-on is installed.
    """
    granted = {c.value for c in capabilities_of(user)}
    if django_apps.is_installed("apps.admissions"):
        from apps.admissions.access import admissions_capabilities

        granted |= admissions_capabilities(user)
    return granted


#: Pages that open only after go-live; for the owner a link to one opens the
#: plan picker instead (static/js/ui.js, initPlanPicker).
LOCKED_URL_NAMES = ("payments:record", "students:student_create", "founding:go_live")


def _plan_picker(context, role, user):
    """The pass prices for an owner whose school isn't live, or None."""
    if context is None or not context.hide_parent_payments or role != Role.SCHOOL_OWNER:
        return None
    from apps.founding.golive import CAN_PICK, price
    from apps.founding.models import GoLive
    from apps.founding.passes import passes_for

    go_live = GoLive.objects.filter(school_id=user.school_id).first()
    if go_live is None or go_live.status not in CAN_PICK:
        return None
    if go_live.term_price is None and go_live.first_import_at is not None:
        price(go_live)  # once: the first time there is something to price
    return {
        "go_live": go_live,
        "passes": passes_for(go_live.term_price, go_live),
        "locked_paths": [reverse(name) for name in LOCKED_URL_NAMES],
    }


def _free_until(role, user):
    """The last free day an owner from before passes sees, or None."""
    if role != Role.SCHOOL_OWNER or getattr(user, "school", None) is None:
        return None
    from django.utils import timezone

    from apps.founding.golive import free_until
    from apps.founding.models import PioneerSettings

    settings = PioneerSettings.load()
    day = free_until(user.school, settings)
    if day is None or day < timezone.localdate():
        return None
    return {"day": day, "discount": settings.founding_discount_percent}


def tenancy(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {
            "nav_sections": [],
            "nav_hrefs": frozenset(),
            "tenant": None,
            "capabilities": frozenset(),
            "enabled_modules": frozenset(),
        }

    context = getattr(request, "tenant", None)
    # The effective role, which promotes Django superusers to platform scope.
    role = context.role if context is not None else getattr(user, "role", None)
    capabilities = _capability_strings(user)
    # Which features this school has. Memoised on the user for the life of the
    # request, so the sidebar, the capability set above and the middleware that
    # guards the URLs all share one query.
    modules = enabled_for_user(user)
    # Capability- and module-gated nav entries need the same answers the views and
    # the middleware will give, or the sidebar offers a link that 403s. See
    # navigation.nav_for.
    sections = nav_for(role, request.path, capabilities, modules)
    tabs = tab_context(role, sections, request.path)
    return {
        "nav_sections": sections,
        # The pages this account may open, for a template that links to one only
        # where the sidebar would: {% url 'x' as x_url %}{% if x_url in nav_hrefs %}.
        "nav_hrefs": frozenset(
            item.href for section in sections for item in section.items if item.available
        ),
        "bottom_nav": tabs["bottom_nav"],
        # Each phone tab's own "more on this tab" tile list -- see
        # apps.core.navigation.tab_context. Keyed "home" / "students" / "payments".
        "tab_tiles": tabs["tab_tiles"],
        # Where a phone header's back arrow goes when a page names nowhere better.
        "home_href": reverse(home_url_name(role)) if role else "/",
        "tenant": context,
        # The school hasn't gone live: some things wear a lock until it does.
        "school_locked": bool(context is not None and context.hide_parent_payments),
        # Before go-live: where the lock cue's button goes (the owner's Go live
        # screen), or "" for staff who can't go live themselves.
        "go_live_href": (
            reverse("founding:go_live")
            if context is not None and context.hide_parent_payments
            and role == Role.SCHOOL_OWNER else ""
        ),
        # The plan picker (week, month, term, three terms) for that owner.
        "plan_picker": _plan_picker(context, role, user),
        "free_until": _free_until(role, user),
        "current_school": getattr(user, "school", None),
        "current_branch": getattr(user, "branch", None),
        "current_role_label": Role(role).label if role in Role.values else "",
        "current_scope": scope_for(role).value,
        # Plain strings so templates can write {% if "manage_academics" in capabilities %}
        "capabilities": capabilities,
        # Module keys, for the handful of places a template asks about a feature
        # rather than about an action -- {% if "messaging" in enabled_modules %}.
        "enabled_modules": modules,
        # What the guided tour needs, as one dict for json_script. The role
        # decides which stops it makes; the id keys the "already seen it" flag so
        # two people sharing an office computer each get their own first run.
        #
        # Auto-start is held back until the account is past its temporary
        # password -- that screen holds them there until they choose one, and a
        # tour of a sidebar they cannot use yet would be a tour of a locked door.
        "tour_config": {
            "role": role or "",
            "userId": user.pk,
            "autoStart": not getattr(user, "must_change_password", False),
        },
    }
