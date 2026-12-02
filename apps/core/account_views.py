"""Me and All services: the two phone pages the bottom bar's last item opens.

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
    return _extra("Record payment", "payments:new", "record")


def class_collection_tile(allowed: dict) -> dict | None:
    """Fees by class rides on the report's own gate: it is a view of the report."""
    if _href("reports:index") not in allowed:
        return None
    return _extra("Fees by class", "reports:by_class", "classes")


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

        groups = [
            (
                "School",
                [
                    _from_sidebar(allowed, "core:school_settings",
                                  "Name, logo and office contacts"),
                    bank_row,
                    _from_sidebar(allowed, "schools:branch_list", "Campuses"),
                    _from_sidebar(allowed, "fees:term_list", "Sessions and terms",
                                  label="Session & terms"),
                    _from_sidebar(allowed, "staff:list", "Who can sign in, and as what",
                                  label="Staff & roles"),
                ],
            ),
            (
                "Account",
                [
                    _from_sidebar(allowed, "accounts:settings",
                                  "Name, email and password"),
                    _extra("Two-step sign-in", "accounts:mfa_setup", "shield",
                           "A code from your phone at sign-in"),
                    _extra("Notifications", "notifications:settings", "bell",
                           "What you are told about, and how"),
                    _from_sidebar(allowed, "core:platform_billing", "Plans and prices"),
                ],
            ),
            (
                "More",
                [
                    _extra("All services", "core:services", "apps",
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
        context["page_title"] = "Me"
        return context


class ServicesView(LoginRequiredMixin, TemplateView):
    """Every page this account may open, as a grid: the sidebar, drawn as tiles."""

    template_name = "core/services.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        sections = _sidebar(self.request)
        allowed = _available_by_href(sections)
        groups = []
        for section in sections:
            tiles = [
                {
                    "label": item.label,
                    "href": item.href,
                    "icon_paths": item.icon_paths,
                    "available": item.available,
                }
                for item in section.items
            ]
            if section.label == "Finance":
                extras = [record_hub_tile(self.request), class_collection_tile(allowed)]
                tiles = [tile for tile in extras if tile] + tiles
            groups.append({"name": section.label or "Overview", "tiles": tiles})
        context["groups"] = groups
        context["page_title"] = "All services"
        return context
