"""The one "Record a payment" screen (``/payments/record/``) and what it asks for.

Step one is the form: the children, the amount, how it was paid. Step two, the
confirm step, is rendered by the server from what step one sent, and carries it
forward in a signed token. Step three is "Checked, then receipted".

The rules live in :mod:`apps.payments.record`, :mod:`apps.payments.allocation` and
:mod:`apps.payments.duplicates`. These views ask them and show what they say.
"""

from __future__ import annotations

import posixpath
from decimal import Decimal

from django.contrib import messages as flash
from django.core import signing
from django.db.models import Q
from django.http import Http404, HttpResponseRedirect, JsonResponse
from django.urls import reverse
from django.utils.http import urlencode
from django.views.generic import RedirectView, TemplateView, View

from apps.academics.models import Class
from apps.audit.models import Category
from apps.audit.recording import record as audit_record
from apps.core.permissions import Capability, CapabilityRequiredMixin
from apps.families.models import Family, FamilyMembership
from apps.students import fees
from apps.students.models import Student, StudentStatus

from . import allocation
from .models import Payment, PaymentMethod, PaymentStatus, PaymentTransaction
from .record import (
    RecordForm,
    confirm_existing,
    fingerprint,
    is_owner,
    siblings_to_suggest,
)

ZERO = Decimal("0")

#: How many matches the search shows.
SEARCH_RESULTS = 5
#: How many confirm steps a session remembers having saved, to refuse a resubmit.
REMEMBERED = 30


def _naira(amount) -> str:
    from apps.core.templatetags.money import naira

    return naira(amount)


def kept_receipt_token(name: str) -> str:
    """A slip already uploaded, carried back to step one without uploading it again."""
    return signing.dumps(name, salt="payments.record.slip") if name else ""


def kept_receipt_from(token: str) -> str:
    if not token:
        return ""
    try:
        return signing.loads(token, salt="payments.record.slip", max_age=60 * 60)
    except signing.BadSignature:
        return ""


class RecordMixin(CapabilityRequiredMixin):
    capability = Capability.RECORD_PAYMENTS


def child_json(child: allocation.SplitChild) -> dict:
    """One child as the screen's script needs them: a card, and the split's inputs."""
    student = child.student
    position = fees.position_for(student)
    return {
        "pk": student.pk,
        "name": student.full_name,
        "initials": student.initials,
        "cls": student.school_class.display_name if student.school_class_id else "",
        "adm": student.admission_number,
        "campus": student.branch.name,
        "balance": str(position.total_owed),
        "balance_label": _naira(position.total_owed),
        # What a share may take: the balance less money already waiting to be checked.
        "owed": str(child.owed),
        "oldest": list(child.oldest) if child.oldest else None,
    }


def search_students(query: str):
    """Active children matching every word, by name, admission number, class or
    parent's name. Tenant-scoped: this school, and this campus for campus staff."""
    students = Student.objects.filter(status=StudentStatus.ACTIVE).select_related(
        "school_class", "branch"
    )
    words = query.split()
    if not words:
        return students.none()
    by_words = Q()
    for word in words:
        by_words &= (
            Q(first_name__icontains=word) | Q(last_name__icontains=word)
            | Q(other_names__icontains=word) | Q(admission_number__icontains=word)
            | Q(parent_name__icontains=word) | Q(school_class__name__icontains=word)
        )
    # "JSS 1A" is a class's display name, not any one of its fields.
    squashed = "".join(words).lower()
    classes = [
        klass.pk for klass in Class.objects.all()
        if squashed and squashed in klass.display_name.replace(" ", "").lower()
    ]
    return students.filter(by_words | Q(school_class_id__in=classes)).order_by(
        "last_name", "first_name", "pk"
    )


class RecordSearchView(RecordMixin, View):
    """The top matches for what has been typed, with each child's balance."""

    def get(self, request):
        query = request.GET.get("q", "").strip()
        exclude = [v for v in request.GET.getlist("not") if v.isdigit()]
        results = []
        if len(query) >= 2:
            found = list(search_students(query).exclude(pk__in=exclude)[:SEARCH_RESULTS])
            results = [child_json(c) for c in allocation.split_children(found)]
        return JsonResponse({"results": results})


class RecordChildView(RecordMixin, View):
    """A picked child: their card, and brothers and sisters who owe to suggest."""

    def get(self, request):
        pk = request.GET.get("student", "")
        student = (
            Student.objects.filter(pk=pk, status=StudentStatus.ACTIVE)
            .select_related("school_class", "branch").first()
            if pk.isdigit() else None
        )
        if student is None:
            raise Http404("No such child here.")
        chosen = [v for v in request.GET.getlist("chosen") if v.isdigit()]
        child = allocation.split_children([student])[0]
        return JsonResponse({
            "child": child_json(child),
            "siblings": [child_json(c) for c in siblings_to_suggest(student, chosen)],
        })


class RecordPaymentView(RecordMixin, TemplateView):
    """Record a payment: one child or several, confirmed now or saved for checking."""

    template_name = "payments/record.html"

    # -- step one ----------------------------------------------------------

    def initial_children(self) -> list[str]:
        """``?student=`` (one or more), or ``?family=``: everyone in it who owes."""
        dropped = set(self.request.GET.getlist("drop"))
        picked = [
            v for v in self.request.GET.getlist("student") if v.isdigit() and v not in dropped
        ]
        family = self.request.GET.get("family", "")
        if family.isdigit() and Family.objects.filter(pk=family).exists():
            members = list(
                Student.objects.filter(
                    pk__in=FamilyMembership.objects.filter(
                        family_id=family, ended_at__isnull=True
                    ).values_list("student_id", flat=True),
                    status=StudentStatus.ACTIVE,
                ).order_by("last_name", "first_name")
            )
            for child in allocation.split_children(members):
                if (child.owed > ZERO and str(child.student.pk) not in picked
                        and str(child.student.pk) not in dropped):
                    picked.append(str(child.student.pk))
        return picked

    def get(self, request, *args, **kwargs):
        form = RecordForm(user=request.user, initial={"children": self.initial_children()})
        return self.step_one(form)

    def step_one(self, form, status=200):
        query = self.request.GET.get("q", "").strip()
        chosen_ids = [s.pk for s in form.students]
        matches = []
        if query and len(query) >= 2:
            # Without scripting, the search is this GET, and each match is a link.
            found = list(search_students(query).exclude(pk__in=chosen_ids)[:SEARCH_RESULTS])
            matches = allocation.split_children(found)
        siblings = siblings_to_suggest(form.students[0], chosen_ids) if form.students else []
        children_data = [child_json(c) for c in form.children]
        order = allocation.oldest_order(form.children)
        rank = {c.student.pk: i for i, c in enumerate(order)}
        context = self.get_context_data(
            form=form,
            step="form",
            matches=matches,
            query=query,
            siblings=siblings,
            children_data=children_data,
            children_rank=rank,
            rows=[
                {"child": c, "data": data, "share": form.custom_value(c)}
                for c, data in zip(form.children, children_data)
            ],
            kept_receipt=kept_receipt_token(form.staged_receipt),
            kept_receipt_name=posixpath.basename(form.staged_receipt).split("-", 1)[-1]
            if form.staged_receipt else "",
            can_credit=form.can_credit,
            add_url=self._add_url(chosen_ids),
            page_title="Record a payment",
        )
        return self.render_to_response(context, status=status)

    def _add_url(self, chosen_ids) -> str:
        return reverse("payments:record") + "?" + urlencode(
            [("student", pk) for pk in chosen_ids]
        )

    # -- steps two and three -----------------------------------------------

    def post(self, request, *args, **kwargs):
        step = request.POST.get("step", "review")
        if step == "review":
            return self.review()
        if step in ("save", "confirm_report"):
            return self.save(step)
        if step == "edit":
            return self.edit()
        return HttpResponseRedirect(reverse("payments:record"))

    def edit(self):
        """"Change something": step one again, filled in from the confirm step."""
        try:
            form = RecordForm.from_token(self.request.POST.get("token", ""), user=self.request.user)
        except signing.BadSignature:
            return HttpResponseRedirect(reverse("payments:record"))
        form.is_valid()
        return self.step_one(form)

    def review(self):
        form = RecordForm(
            self.request.POST, self.request.FILES, user=self.request.user,
            staged_receipt=kept_receipt_from(self.request.POST.get("kept_receipt", "")),
        )
        if not form.is_valid():
            return self.step_one(form, status=400)
        return self.confirm_step(form, form.token())

    def confirm_step(self, form, token, *, notice="", status=200, reason_error=""):
        match = form.duplicate()
        visible = None
        if match is not None and match.payment is not None:
            visible = Payment.objects.filter(pk=match.payment.pk).first()
        cleaned = form.cleaned_data
        context = self.get_context_data(
            form=form,
            step="confirm",
            token=token,
            shares=form.shares,
            total=cleaned["amount"],
            method=cleaned["method"],
            method_label=form.method_label,
            is_cash=cleaned["method"] == PaymentMethod.CASH,
            reference=cleaned.get("reference", ""),
            date_paid=cleaned["date_paid"],
            label=dict(form.fields["label"].choices).get(cleaned["label"], ""),
            has_slip=bool(form.staged_receipt),
            duplicate=match,
            duplicate_url=visible.get_absolute_url() if visible else "",
            notice=notice,
            reason_error=reason_error,
            page_title="Check and record",
        )
        return self.render_to_response(context, status=status)

    def save(self, step):
        request = self.request
        token = request.POST.get("token", "")
        try:
            form = RecordForm.from_token(token, user=request.user)
        except signing.BadSignature:
            flash.error(
                request,
                "That page was open too long, so nothing was saved. Enter the payment again.",
            )
            return HttpResponseRedirect(reverse("payments:record"))

        nonce = form.payload["nonce"]
        done = request.session.get("recorded_payments", {})
        if nonce in done:
            # The same confirm step sent twice: show what the first one saved.
            flash.info(request, "That payment was already recorded, so it was not added again.")
            return HttpResponseRedirect(done[nonce])

        if not form.is_valid():
            # Something moved since the confirm step: a balance, a term, a child.
            flash.error(request, "Something changed since you checked this, so nothing was saved.")
            return self.step_one(form, status=409)

        if fingerprint(form.children) != form.payload["seen"]:
            return self.confirm_step(
                form, form.token(),
                notice="A payment for this child changed since you opened this page, so "
                       "nothing was saved. Check the figures below again.",
                status=409,
            )

        match = form.duplicate()
        if step == "confirm_report":
            return self.confirm_report(form, match, nonce)

        reason = " ".join(request.POST.get("duplicate_reason", "").split())[:250]
        if match is not None and not reason:
            return self.confirm_step(
                form, token,
                reason_error="Say why this is a different payment, so the record explains itself.",
                status=400,
            )

        confirm = request.POST.get("action") == "confirm"
        if confirm and form.staged_receipt and not request.POST.get("receipt_checked"):
            # Nothing reads the picture for us: confirming on the strength of a slip
            # needs the person to say they looked at it.
            return self.confirm_step(
                form, token,
                notice="Check the slip against the child and the amount, and tick the box, "
                       "or save it for checking later.",
                status=400,
            )
        try:
            txn, payments, repeated = form.save(confirm=confirm)
        except allocation.AllocationError as refused:
            form.add_error(None, str(refused))
            return self.step_one(form, status=400)

        if match is not None and not repeated:
            audit_record(
                action="payment.duplicate_recorded",
                category=Category.MONEY,
                target_type=PaymentTransaction._meta.label,
                target_id=txn.pk,
                target_label=txn.number,
                school_id=txn.school_id,
                branch_id=txn.branch_id,
                changes={
                    "reason": [None, reason],
                    "looked_like": [None, match.transaction.number],
                },
            )
        if repeated:
            flash.info(
                request,
                f"{_naira(txn.amount)} was already recorded a moment ago, so it was not "
                f"added again.",
            )
        url = reverse("payments:recorded", args=[payments[0].pk])
        self._remember(nonce, url)
        return HttpResponseRedirect(url)

    def confirm_report(self, form, match, nonce):
        posted = self.request.POST.get("report", "")
        if match is None or not match.can_confirm_instead or str(match.payment.pk) != posted:
            flash.error(self.request, "That report is no longer waiting to be checked.")
            return self.confirm_step(form, form.token(), status=409)
        try:
            payment = confirm_existing(match.payment, user=self.request.user)
        except allocation.AllocationError as refused:
            flash.error(self.request, str(refused))
            return self.confirm_step(form, form.token(), status=409)
        flash.success(
            self.request,
            f"The parent's report of {_naira(match.amount)} is confirmed. Nothing new was added.",
        )
        url = reverse("payments:recorded", args=[payment.pk])
        self._remember(nonce, url)
        return HttpResponseRedirect(url)

    def _remember(self, nonce, url):
        done = dict(self.request.session.get("recorded_payments", {}))
        done[nonce] = url
        if len(done) > REMEMBERED:
            done = dict(list(done.items())[-REMEMBERED:])
        self.request.session["recorded_payments"] = done


class RecordRedirectView(RedirectView):
    """The old record screens. Every link to them still lands on the one screen."""

    permanent = True
    query_string = False

    def get_redirect_url(self, *args, **kwargs):
        kept = [
            (key, value)
            for key in ("student", "family")
            for value in self.request.GET.getlist(key)
            if value.isdigit()
        ]
        url = reverse("payments:record")
        return f"{url}?{urlencode(kept)}" if kept else url


class RecordedView(RecordMixin, TemplateView):
    """"Checked, then receipted": what was recorded, for each child, and what is left."""

    template_name = "payments/recorded.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        payment = (
            Payment.objects.select_related("student__school_class", "term", "transaction")
            .filter(pk=self.kwargs["pk"]).first()
        )
        if payment is None:
            raise Http404("No such payment.")
        txn = payment.transaction
        if txn is not None and txn.is_shared:
            payments = list(
                Payment.objects.filter(transaction=txn).exclude(status=PaymentStatus.VOID)
                .select_related("student__school_class", "term").order_by("pk")
            )
            total = txn.amount
        else:
            payments = [payment]
            total = payment.amount
        rows = [
            {"payment": p, "left": fees.position_for(p.student).total_owed} for p in payments
        ]
        term = payment.term
        context.update({
            "payment": payment,
            "txn": txn,
            "rows": rows,
            "total": total,
            "shared": len(rows) > 1,
            "pending": payment.status == PaymentStatus.PENDING,
            "left": rows[0]["left"] if rows else ZERO,
            "term_word": term.get_sequence_display().lower() if term else "term",
            "page_title": (
                "Saved for checking" if payment.status == PaymentStatus.PENDING
                else "Checked, then receipted"
            ),
        })
        return context


__all__ = [
    "RecordChildView", "RecordPaymentView", "RecordRedirectView", "RecordSearchView",
    "RecordedView", "is_owner", "PaymentTransaction",
]
