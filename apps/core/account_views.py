"""Me and the Menu: the two phone pages the bottom bar's last item opens.

Neither page decides anything about access itself. Both are built from the
sidebar that :func:`apps.core.navigation.nav_for` already resolved for this
account, so a module the school has not enabled, or a capability the account
lacks, is missing here for exactly the same reason it is missing there. The few
rows that are not sidebar entries (two-step sign-in, notification settings) are
pages every signed-in account may open.
"""

from __future__ import annotations

from django.contrib.auth.mixins import LoginRequiredMixin
from django.urls import NoReverseMatch, reverse
from django.views.generic import TemplateView

from .navigation import ICONS
from .roles import Role

#: Outline glyphs for the rows that are not sidebar entries, on the 24px grid.
EXTRA_ICONS = {
    "record": ["M12 4.5v15m7.5-7.5h-15"],
    "classes": ["M3.75 4.5h16.5v15H3.75zM3.75 9.75h16.5M9.75 9.75v9.75"],
    "shield": [
        "M12 3.75 19.5 6v5.25c0 4.5-3.15 7.5-7.5 9-4.35-1.5-7.5-4.5-7.5-9V6L12 3.75Z",
        "m9 12 2.25 2.25L15 10.5",
    ],
    "bell": [
        "M6 8.25a6 6 0 1 1 12 0c0 6.75 3 7.5 3 7.5H3s3-.75 3-7.5Z",
        "M9.75 19.5a2.25 2.25 0 0 0 4.5 0",
    ],
    "bank": ["M3 10l9-6 9 6M5 10v8M19 10v8M9.5 10v8M14.5 10v8M3 21h18"],
    "apps": [
        "M4.5 4.5h5.25v5.25H4.5zM14.25 4.5h5.25v5.25h-5.25zM4.5 14.25h5.25v5.25H4.5z"
        "M14.25 14.25h5.25v5.25h-5.25z",
    ],
}


def _sidebar(request):
    """This account's resolved sidebar, as the shell already computed it."""
    from .context_processors import tenancy

    return tenancy(request)["nav_sections"]


def _available_by_href(sections) -> dict:
    return {
        item.href: item
        for section in sections
        for item in section.items
        if item.available
    }


def _href(url_name: str) -> str | None:
    try:
        return reverse(url_name)
    except NoReverseMatch:
        return None


def _extra(label: str, url_name: str, icon: str, sub: str = "") -> dict | None:
    href = _href(url_name)
    if href is None:
        return None
    return {
        "label": label,
        "sub": sub,
        "href": href,
        "icon_paths": EXTRA_ICONS.get(icon) or ICONS.get(icon, []),
        "available": True,
    }


def _from_sidebar(allowed: dict, url_name: str, sub: str = "", label: str = "") -> dict | None:
    href = _href(url_name)
    item = allowed.get(href) if href else None
    if item is None:
        return None
    return {
        "label": label or item.label,
        "sub": sub,
        "href": item.href,
        "icon_paths": item.icon_paths,
        "available": True,
    }


def record_hub_tile(request) -> dict | None:
    """Record a payment, for an account that may record one."""
    from .context_processors import _capability_strings

    if "record_payments" not in _capability_strings(request.user):
        return None
    return _extra("Record payment", "payments:record", "record")


def class_collection_tile(allowed: dict) -> dict | None:
    """Fees by class rides on the report's own gate: it is a view of the report."""
    if _href("reports:index") not in allowed:
        return None
    return _extra("Fees by class", "reports:by_class", "classes")


def _pass_row(school, user) -> dict | None:
    """The owner's live pass, for the Me tab: which one and when it ends."""
    if school is None or school.paid_until is None or user.role != Role.SCHOOL_OWNER:
        return None
    from apps.founding.models import GoLive, PassKind

    kind = GoLive.objects.filter(school=school).values_list("pass_kind", flat=True).first()
    titles = {PassKind.WEEK: "1 Week", PassKind.MONTH: "1 Month", PassKind.TERM: "1 Term",
              PassKind.THREE_TERMS: "3 Terms"}
    return {"title": f"{titles.get(kind, 'Pass')} pass", "until": school.paid_until}


def _tier_plans(school, user) -> dict | None:
    """Every tier and what its passes cost, for an owner's Me tab, always: like
    an app's plans in its settings. The school's own tier is marked."""
    if school is None or user.role != Role.SCHOOL_OWNER:
        return None
    from apps.founding.models import GoLive, PioneerSettings
    from apps.founding.overview import KINDS, TITLES, price_rows
    from apps.founding.passes import discount_for

    settings = PioneerSettings.load()
    go_live = GoLive.objects.filter(school=school).first()
    discount = discount_for(go_live, settings=settings) if go_live else settings.founding_discount_percent
    rows = price_rows(discount)
    if not rows:
        return None
    titles = [TITLES[kind] for kind in KINDS]
    return {
        "discount": discount,
        "yours": go_live.tier if go_live else None,
        "tiers": [
            {"tier": row.tier, "prices": list(zip(titles, row.cells))}
            for row in rows
        ],
    }


class MeView(LoginRequiredMixin, TemplateView):
    """The account's own page: who you are, your school's settings, your settings."""

    template_name = "core/me.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        allowed = _available_by_href(_sidebar(self.request))
        school = getattr(user, "school", None)

        from .context_processors import _capability_strings

        bank_row = None
        if school is not None and "manage_school_profile" in _capability_strings(user):
            sub = (
                f"{school.bank_name} · ••••{school.bank_account_number[-4:]}"
                if school.has_bank_account else "Where parents pay — not set yet"
            )
            bank_row = _extra("School account", "core:payment_account", "bank", sub)

        many_campuses = False
        if school is not None:
            from apps.schools.models import Branch

            many_campuses = Branch.all_objects.filter(school=school).count() > 1

        groups = [
            (
                "School",
                [
                    _from_sidebar(allowed, "core:school_settings", "Name, logo and contacts"),
                    bank_row,
                    # Campuses only once a school runs more than one; a
                    # single-campus school adds one from School settings.
                    _from_sidebar(allowed, "schools:branch_list", "Your campuses")
                    if many_campuses else None,
                    _from_sidebar(allowed, "fees:term_list", "Set the session, terms and fees",
                                  label="Session, terms & fees")
                    # A bursar has no Terms page; give them the fees themselves.
                    or _from_sidebar(allowed, "fees:structure_list", "What each class pays"),
                    _from_sidebar(allowed, "staff:list", "Invite and manage staff",
                                  label="Staff & roles"),
                ],
            ),
            (
                "Account",
                [
                    _from_sidebar(allowed, "accounts:settings",
                                  "Name, email, password and plan"),
                    _extra("Two-step sign-in", "accounts:mfa_setup", "shield",
                           "A code from your phone at sign-in"),
                    _from_sidebar(allowed, "core:platform_billing", "Plans and prices"),
                ],
            ),
            (
                "More",
                [
                    _extra("Menu", "core:services", "apps",
                           "Everything you can open, in one place"),
                ],
            ),
        ]
        context["groups"] = [
            {"name": name, "rows": [row for row in rows if row]}
            for name, rows in groups
            if any(rows)
        ]
        full_name = user.get_full_name() or user.get_username()
        context["display_name"] = full_name
        context["initials"] = "".join(part[0] for part in full_name.split()[:2]).upper()
        context["school_name"] = school.name if school else ""
        context["pass_row"] = _pass_row(school, user)
        context["tier_plans"] = _tier_plans(school, user)
        context["page_title"] = "Me"
        return context


#: The Menu's groups, in order, and which sidebar pages go in each (the owner's
#: review, 19 Dec). A page the sidebar offers that is not named here keeps its
#: sidebar section (Platform, Admissions, Communication) after these, so nothing
#: the account may open goes missing. Dashboard and the separate Terms row are
#: left out: Home is in the bar, and terms are set with the fees.
MENU_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Money", ("payments:record", "payments:index", "payments:shared_list",
               "reports:by_class", "fees:structure_list")),
    ("People", ("students:student_list", "families:list", "onboarding:index",
                "staff:list")),
    ("School", ("results:index", "academics:class_list", "academics:subject_list",
                "fees:term_list", "schools:branch_list")),
    ("Reports", ("reports:index",)),
    ("Parents", ("parent_app:index",)),
    ("Settings", ("core:school_settings", "core:payment_account",
                  "accounts:settings")),
)
MENU_LEAVE_OUT = ("Dashboard",)
MENU_LABELS = {
    "fees:term_list": "Session, terms & fees",
    "schools:branch_list": "Campuses",
}


class ServicesView(LoginRequiredMixin, TemplateView):
    """The Menu: every page this account may open, grouped by what it is for."""

    template_name = "core/services.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        sections = _sidebar(self.request)
        allowed = _available_by_href(sections)

        def tile(item):
            return {
                "label": item.label,
                "href": item.href,
                "icon_paths": item.icon_paths,
                "available": item.available,
            }

        def key(item):
            # Pages not built yet all have href "#": tell them apart by label.
            return item.href if item.available else f"#{item.label}"

        # Every sidebar page, by href, plus the pages the sidebar has no row for.
        by_name: dict[str, dict] = {}
        for section in sections:
            for item in section.items:
                if item.label not in MENU_LEAVE_OUT:
                    by_name.setdefault(key(item), tile(item))
        extras = {
            "payments:record": record_hub_tile(self.request),
            "reports:by_class": class_collection_tile(allowed),
        }
        school = getattr(self.request.user, "school", None)
        if school is not None and _href("core:school_settings") in allowed:
            extras["core:payment_account"] = _extra(
                "School account", "core:payment_account", "bank")

        many_campuses = False
        if school is not None:
            from apps.schools.models import Branch

            many_campuses = Branch.all_objects.filter(school=school).count() > 1

        used: set[str] = set()
        groups = []
        for name, url_names in MENU_GROUPS:
            tiles = []
            for url_name in url_names:
                if url_name == "schools:branch_list" and school is not None and not many_campuses:
                    used.add(_href(url_name) or "")
                    continue
                href = _href(url_name)
                found = extras.get(url_name) or (by_name.get(href) if href else None)
                if not found or href in used:
                    continue
                used.add(href)
                found = dict(found)
                if url_name in MENU_LABELS:
                    found["label"] = MENU_LABELS[url_name]
                tiles.append(found)
            if tiles:
                groups.append({"name": name, "tiles": tiles})

        # Anything else the sidebar offers, under its own section's name.
        for section in sections:
            rest = []
            for item in section.items:
                if item.label in MENU_LEAVE_OUT or key(item) in used:
                    continue
                used.add(key(item))
                rest.append(by_name[key(item)])
            if rest:
                groups.append({"name": section.label or "More", "tiles": rest})

        context["groups"] = groups
        context["page_title"] = "Menu"
        return context
