"""The school's side of the parent app, at /parent-app/ (module ``parents``).

* **Parent app**: where parents go, whether they can pay (the school account), the
  payments parents reported that are waiting for a check, and the payment rules.
* **Pay codes**: each child's code by class, for fee slips. Parents type it in a
  transfer's narration, and anyone can pay with it without signing in.
* **Phone numbers**: parents find their child by the number on file, so this lists
  the parents asking to be added and the children no parent can find by phone,
  with a way to fix each (``edit_parent_phones``, which a bursar holds).

Checking what parents report is not here: it is Pending receipts, where every
payment handed in is checked the same way.
"""

from __future__ import annotations

from urllib.parse import quote

import segno
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Sum
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.safestring import mark_safe
from django.views.generic import TemplateView

from apps.academics.models import Class
from apps.core.permissions import Capability, CapabilityRequiredMixin, has_capability
from apps.payments.models import Payment, PaymentSource, PaymentStatus
from apps.schools.models import School
from apps.students.models import Student, StudentStatus

from . import services
from .models import NumberRequest, NumberRequestStatus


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
        "Find your child with the phone number the school has for you."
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
            "hint": "Your school only",
            "url": site_link("parents:school", school.slug),
        })
    links.append({
        "label": "Pay school fees (any school)",
        "hint": "Parents pick the school",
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
            "unreachable_count": len(services.unreachable(Student.objects.all())),
            "asking_count": NumberRequest.objects.filter(status=NumberRequestStatus.OPEN).count(),
        })
        return context


class PhonesView(CapabilityRequiredMixin, TemplateView):
    """Parents asking to be added, and children no parent can find by phone."""

    capability = Capability.VIEW_PARENT_APP
    template_name = "parents/staff/phones.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        students = Student.objects.all()
        asking = list(
            NumberRequest.objects.filter(status=NumberRequestStatus.OPEN)
            .select_related("school_class")
        )
        context.update({
            "page_title": "Parent phone numbers",
            "asking": [
                {"request": item, "candidates": services.request_candidates(item, students)}
                for item in asking
            ],
            "unreachable": self._with_errors(services.unreachable(students), kwargs.get("errors", {})),
            "can_edit": has_capability(self.request.user, Capability.EDIT_PARENT_PHONES),
        })
        return context

    @staticmethod
    def _with_errors(students, errors):
        """Each child with what was typed and what was wrong, after a failed save."""
        for student in students:
            error = errors.get(student.pk) or {}
            student.fix_typed = error.get("typed", student.parent_phone)
            student.fix_error = error.get("message", "")
        return students

    def post(self, request):
        if not has_capability(request.user, Capability.EDIT_PARENT_PHONES):
            raise PermissionDenied
        action = request.POST.get("action", "")
        if action == "fix":
            return self._fix(request)
        number_request = NumberRequest.objects.filter(
            pk=request.POST.get("request") or 0, status=NumberRequestStatus.OPEN
        ).first()
        if number_request is None:
            messages.info(request, "Already done.")
            return redirect("parent_app:phones")
        if action == "dismiss":
            number_request.status = NumberRequestStatus.DISMISSED
            number_request.handled_by = request.user
            number_request.handled_at = timezone.now()
            number_request.save(update_fields=["status", "handled_by", "handled_at", "updated_at"])
            messages.success(request, "Dismissed.")
            return redirect("parent_app:phones")
        if action == "save":
            student = Student.objects.filter(
                pk=request.POST.get("student") or 0, status=StudentStatus.ACTIVE
            ).first()
            if student is None:
                raise PermissionDenied
            services.save_requested_number(number_request, student, request.user)
            messages.success(request, f"Saved for {student.full_name}.")
            return redirect("parent_app:phones")
        return redirect("parent_app:phones")

    def _fix(self, request):
        student = Student.objects.filter(
            pk=request.POST.get("student") or 0, status=StudentStatus.ACTIVE
        ).first()
        if student is None:
            raise PermissionDenied
        typed = request.POST.get("phone", "").strip()[:20]
        phone = services.usable_phone(typed)
        if not phone:
            return self.render_to_response(self.get_context_data(
                errors={student.pk: {"typed": typed, "message": "Enter a mobile like 0803 123 4567."}}
            ), status=400)
        services.save_parent_phone(student, phone, field="parent_phone")
        messages.success(request, f"Saved for {student.full_name}.")
        return redirect("parent_app:phones")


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
