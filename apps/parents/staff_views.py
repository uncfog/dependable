"""The school's side of the parent app, at /parent-app/ (module ``parents``).

* **Parent app**: where parents go, whether they can pay (the school account), the
  payments parents reported that are waiting for a check, and the payment rule.
* **Pay codes**: each child's code by class, for fee slips. Parents type it in a
  transfer's narration, and anyone can pay with it without signing in.

Checking what parents report is not here: it is Pending receipts, where every
payment handed in is checked the same way.
"""

from __future__ import annotations

from django.contrib import messages
from django.db.models import Count, Sum
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import TemplateView

from apps.academics.models import Class
from apps.core.permissions import Capability, CapabilityRequiredMixin, has_capability
from apps.payments.models import Payment, PaymentSource, PaymentStatus
from apps.schools.models import School
from apps.students.models import Student, StudentStatus

from . import services
from .models import SPLIT_RULE_HINTS, ParentAppSettings, ParentLink, SplitRule


def _school(request):
    return School.all_objects.filter(pk=request.user.school_id).first()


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
        students = Student.objects.filter(status=StudentStatus.ACTIVE)
        linked = (
            ParentLink.objects.filter(student__in=students, ended_at__isnull=True)
            .values("student").distinct().count()
        )
        rule = services.split_rule_for(school) if school else SplitRule.PROPORTIONAL
        context.update({
            "page_title": "Parent app",
            "school": school,
            "parents_url": request.build_absolute_uri(reverse("parents:start")),
            "paycode_url": request.build_absolute_uri(reverse("parents:paycode")),
            "waiting_count": waiting["count"] or 0,
            "waiting_total": waiting["total"] or 0,
            "linked_count": linked,
            "student_count": students.count(),
            "rule": rule,
            "rules": [
                {"value": value, "label": label, "hint": SPLIT_RULE_HINTS[value],
                 "checked": value == rule}
                for value, label in SplitRule.choices
            ],
            "can_manage": has_capability(request.user, Capability.MANAGE_PARENT_APP),
            "can_set_account": has_capability(request.user, Capability.MANAGE_SCHOOL_PROFILE),
        })
        return context

    def post(self, request, *args, **kwargs):
        if not has_capability(request.user, Capability.MANAGE_PARENT_APP):
            from django.core.exceptions import PermissionDenied

            raise PermissionDenied("Only the school owner changes the payment rules.")
        school = _school(request)
        rule = request.POST.get("split_rule")
        if school is None or rule not in SplitRule.values:
            messages.error(request, "Choose how a part payment is shared.")
            return redirect("parent_app:index")
        ParentAppSettings.objects.update_or_create(school=school, defaults={"split_rule": rule})
        messages.success(request, "Payment rules saved.")
        return redirect("parent_app:index")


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
