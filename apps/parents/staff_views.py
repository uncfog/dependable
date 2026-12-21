"""The school's side of the parent app, at /parent-app/ (module ``parents``).

* **Parent app**: where parents go, whether they can pay (the school account), the
  payments parents reported that are waiting for a check, and the payment rules.
* **Parents' emails**: a CSV of the parents who typed an email when paying and
  ticked "Send me receipts and updates", for the school's own use. Only for those
  who manage the school's profile.
* **Pay codes**: each child's code by class, for fee slips. Parents type it in a
  transfer's narration, and anyone can pay with it without signing in.

Checking what parents report is not here: it is Pending receipts, where every
payment handed in is checked the same way.
"""

from __future__ import annotations

from urllib.parse import quote

import segno
from django.conf import settings
from django.db.models import Count, Sum
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.views import View
from django.views.generic import TemplateView

from apps.academics.models import Class
from apps.core.permissions import Capability, CapabilityRequiredMixin, has_capability
from apps.payments import lock
from apps.payments.models import Payment, PaymentSource, PaymentStatus
from apps.schools.models import School
from apps.students.models import Student, StudentStatus

from . import services
from .models import ParentPayment


def _school(request):
    return School.all_objects.filter(pk=request.user.school_id).first()


def site_link(name: str, *args) -> str:
    """An address to hand to parents, on the site's real address.

    Built from ``PUBLIC_BASE_URL`` only, never from the request's host: staff may
    be on a Railway address or a preview, and a link sent to a whole school must
    point at the live site. Without the setting this is the bare path, and the
    page says the site address is missing instead of offering WhatsApp or a poster.
    """
    path = reverse(name, args=args)
    base = (settings.PUBLIC_BASE_URL or "").rstrip("/")
    return f"{base}{path}" if base else path


def parent_message(school, link: str) -> str:
    """What the school sends to parents, word for word (16 Dec review, fix 11)."""
    name = school.name if school else "the school"
    return (
        f"You can now pay {name}'s school fees from home: {link}. "
        "Your child's pay code is on the fee slip, or ask the school office."
    )


def whatsapp_href(message: str) -> str:
    """A WhatsApp share link: the parent's own app picks who it goes to."""
    return "https://wa.me/?text=" + quote(message, safe="")


def share_links(school):
    """The parents' addresses on the share page, each with its share message."""
    links = []
    if school:
        links.append({
            "label": f"Pay {school.name}'s fees",
            "hint": "Opens your school's page, ready for a pay code.",
            "url": site_link("parents:school", school.slug),
        })
    links.append({
        "label": "Pay school fees (any school)",
        "hint": "Parents pick the school first.",
        "url": site_link("parents:find_school"),
    })
    for link in links:
        link["whatsapp"] = whatsapp_href(parent_message(school, link["url"]))
    return links


class ParentAppView(CapabilityRequiredMixin, TemplateView):
    capability = Capability.VIEW_PARENT_APP
    template_name = "parents/staff/index.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        request = self.request
        school = _school(request)
        if lock.is_locked(request):
            held = lock.waiting(request)
            waiting = {"count": held.count, "total": held.total}
        else:
            waiting = Payment.objects.filter(
                source=PaymentSource.PARENT, status=PaymentStatus.PENDING
            ).aggregate(count=Count("id"), total=Sum("amount"))
        context.update({
            "page_title": "Parent app",
            "school": school,
            "share_links": share_links(school),
            "site_address_set": bool(settings.PUBLIC_BASE_URL),
            "waiting_count": waiting["count"] or 0,
            "waiting_total": waiting["total"] or 0,
            "can_set_account": has_capability(request.user, Capability.MANAGE_SCHOOL_PROFILE),
            "email_count": len(parent_emails(school)),
        })
        return context


def parent_emails(school) -> list[dict]:
    """One row per email address that agreed to updates, newest name and phone kept."""
    rows: dict[str, dict] = {}
    for report in ParentPayment.objects.filter(
        school=school, updates_ok=True,
    ).exclude(payer_email="").order_by("created_at"):
        key = report.payer_email.strip().lower()
        rows[key] = {
            "email": report.payer_email.strip(), "name": report.payer_name,
            "phone": report.payer_phone, "last_paid": report.created_at.date().isoformat(),
        }
    return sorted(rows.values(), key=lambda row: row["name"].lower())


class ParentEmailsView(CapabilityRequiredMixin, View):
    """``/parent-app/emails.csv``: the parents who agreed to receipts and updates."""

    capability = Capability.MANAGE_SCHOOL_PROFILE

    def get(self, request):
        import csv

        from django.http import HttpResponse

        school = _school(request)
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="parent-emails.csv"'
        writer = csv.writer(response)
        writer.writerow(["Email", "Name", "Phone", "Last paid"])
        for row in parent_emails(school):
            writer.writerow([row["email"], row["name"], row["phone"], row["last_paid"]])
        return response


class PosterView(CapabilityRequiredMixin, TemplateView):
    """An A4 poster for the school gate: the link, a QR code and three steps."""

    capability = Capability.VIEW_PARENT_APP
    template_name = "parents/staff/poster.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        school = _school(self.request)
        url = share_links(school)[0]["url"]
        qr = segno.make(url, error="m") if settings.PUBLIC_BASE_URL else None
        context.update({
            "page_title": "Poster for parents",
            "school": school,
            "url": url,
            "display_url": url.split("://", 1)[-1],
            "qr_svg": mark_safe(qr.svg_inline(scale=8, border=2, omitsize=True)) if qr else "",
        })
        return context


class PayCodesView(CapabilityRequiredMixin, TemplateView):
    capability = Capability.VIEW_PARENT_APP
    template_name = "parents/staff/pay_codes.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        classes = list(
            Class.objects.annotate(
                roll=Count("students", filter=models_active())
            ).filter(roll__gt=0).select_related("branch")
        )
        wanted = self.request.GET.get("class", "")
        chosen = next((k for k in classes if str(k.pk) == wanted), classes[0] if classes else None)
        students = []
        if chosen is not None:
            students = list(
                Student.objects.filter(school_class=chosen, status=StudentStatus.ACTIVE)
                .order_by("last_name", "first_name")
            )
        codes = services.pay_codes_for(students)
        context.update({
            "page_title": "Pay codes",
            "classes": classes,
            "chosen": chosen,
            "rows": [{"student": s, "code": codes[s.pk]} for s in students],
        })
        return context


def models_active():
    from django.db.models import Q

    return Q(students__status=StudentStatus.ACTIVE)
