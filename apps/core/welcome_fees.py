"""Your fees: step 5 of sign-up, the school fees for each class in one screen.

After "Where parents pay" and before Go live. The school says which term it is
in, then types one amount per class. Each amount becomes that class's fee
structure for the term, with a single "School fees" line. Anything finer (books,
uniform, a second line) is done later on Fee structures; this step never
overwrites a class whose structure has more than that one line.

Blank boxes are left alone, and Skip goes straight on, so nobody is stuck here.
The page also works after sign-up (``/welcome/fees/``), as a quick way to price
every class at once.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.db import transaction
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import View

from apps.academics.models import Class
from apps.fees.models import FeeComponent, FeeStructure, Term, TermSequence
from apps.schools.models import Branch

from .forms import MoneyInput, clean_money_text
from .permissions import Capability, CapabilityRequiredMixin

LINE = "School fees"
MAX_AMOUNT = Decimal("100000000")  # ₦100m a term: anything above is a typo


def guess_session(today: date) -> tuple[str, int]:
    """The Nigerian school year runs September to July: (session, term) for today."""
    start = today.year if today.month >= 9 else today.year - 1
    if today.month >= 9:
        term = TermSequence.FIRST
    elif today.month <= 3:
        term = TermSequence.SECOND
    else:
        term = TermSequence.THIRD
    return f"{start}/{start + 1}", term


def _sessions(today: date) -> list[str]:
    start = today.year if today.month >= 9 else today.year - 1
    return [f"{year}/{year + 1}" for year in (start - 1, start, start + 1)]


class WelcomeFeesView(CapabilityRequiredMixin, View):
    capability = Capability.MANAGE_FEES
    template_name = "core/welcome_fees.html"

    # -- where things are ----------------------------------------------------

    def branches(self):
        school = getattr(self.request.user, "school", None)
        if school is None:
            raise Http404("This account is not attached to a school.")
        return list(Branch.objects.filter(school=school).order_by("pk"))

    def next_url(self) -> str:
        wanted = self.request.POST.get("next") or self.request.GET.get("next") or ""
        if wanted and url_has_allowed_host_and_scheme(
            wanted, allowed_hosts={self.request.get_host()},
            require_https=self.request.is_secure(),
        ):
            return wanted
        return reverse("fees:structure_list")

    def is_welcome(self) -> bool:
        return (self.request.POST.get("welcome") or self.request.GET.get("welcome")) == "1"

    def current_terms(self, branches) -> dict[int, Term]:
        return {
            term.branch_id: term
            for term in Term.objects.filter(branch__in=branches, is_current=True)
        }

    def rows(self, branches, terms, typed=None):
        """One row per class: its box, or the total if it has a finer structure."""
        classes = list(
            Class.objects.filter(branch__in=branches, is_active=True)
            .select_related("branch")
            .order_by("branch_id", "level", "year_in_level", "stream")
        )
        structures = {
            (s.school_class_id, s.term_id): s
            for s in FeeStructure.objects.filter(
                school_class__in=classes, term__in=terms.values()
            ).prefetch_related("components")
        }
        rows = []
        for klass in classes:
            term = terms.get(klass.branch_id)
            structure = structures.get((klass.pk, term.pk)) if term else None
            components = list(structure.components.all()) if structure else []
            finer = len(components) > 1 or (len(components) == 1 and components[0].name != LINE)
            key = f"class_{klass.pk}"
            if typed is not None:
                value = typed.get(key, "")
            else:
                value = components[0].amount if components and not finer else ""
            rows.append({
                "klass": klass,
                "key": key,
                "finer": finer,
                "total": structure.total if structure else None,
                "input": MoneyInput(attrs={
                    "id": key, "class": "field-input", "aria-describedby": "fees-help",
                }).render(key, value),
            })
        return rows

    # -- the page ------------------------------------------------------------

    def page(self, request, branches, terms, typed=None, errors=None, status=200):
        session, sequence = guess_session(date.today())
        existing = next(iter(terms.values()), None)
        return render(request, self.template_name, {
            "page_title": "Your fees",
            "welcome": self.is_welcome(),
            "next_url": self.next_url(),
            "rows": self.rows(branches, terms, typed),
            "has_term": bool(terms) and len(terms) == len(branches),
            "term": existing,
            "sessions": _sessions(date.today()),
            "sequences": TermSequence.choices,
            "picked_session": (typed or {}).get("session") or session,
            "picked_sequence": int((typed or {}).get("sequence") or sequence),
            "errors": errors or {},
            "many_campuses": len(branches) > 1,
        }, status=status)

    def get(self, request):
        branches = self.branches()
        return self.page(request, branches, self.current_terms(branches))

    def post(self, request):
        branches = self.branches()
        terms = self.current_terms(branches)
        data = request.POST
        errors: dict[str, str] = {}

        session = data.get("session", "")
        try:
            sequence = int(data.get("sequence", ""))
        except ValueError:
            sequence = 0
        needs_term = len(terms) < len(branches)
        if needs_term:
            if session not in _sessions(date.today()):
                errors["session"] = "Choose the session."
            if sequence not in TermSequence.values:
                errors["sequence"] = "Choose the term."

        amounts: dict[int, Decimal] = {}
        for key, raw in data.items():
            if not key.startswith("class_"):
                continue
            text = clean_money_text(raw)
            if not text:
                continue
            try:
                amount = Decimal(text)
            except InvalidOperation:
                errors[key] = "Type an amount like 50,000."
                continue
            if amount < 0 or amount >= MAX_AMOUNT:
                errors[key] = "Type an amount like 50,000."
                continue
            try:
                amounts[int(key.removeprefix("class_"))] = amount
            except ValueError:
                continue

        if errors:
            messages.error(request, "Check the boxes marked below.")
            return self.page(request, branches, terms, typed=data, errors=errors, status=400)

        saved = self.save(branches, terms, session, sequence, amounts)
        if saved:
            messages.success(
                request, f"School fees saved for {saved} class{'' if saved == 1 else 'es'}."
            )
        return HttpResponseRedirect(self.next_url())

    @transaction.atomic
    def save(self, branches, terms, session, sequence, amounts) -> int:
        for branch in branches:
            if branch.pk in terms:
                continue
            term, _ = Term.objects.get_or_create(
                branch=branch, academic_year=session, sequence=sequence,
                defaults={
                    "school_id": branch.school_id,
                    "name": f"{TermSequence(sequence).label} {session}",
                },
            )
            if not term.is_current:
                term.is_current = True
                term.save()
            terms[branch.pk] = term

        classes = Class.objects.filter(
            pk__in=amounts, branch__in=branches, is_active=True
        ).select_related("branch")
        saved = 0
        for klass in classes:
            term = terms[klass.branch_id]
            if term.is_past:
                continue
            structure, _ = FeeStructure.objects.get_or_create(
                school_class=klass, term=term,
                defaults={"branch": klass.branch, "school_id": klass.school_id},
            )
            components = list(structure.components.all())
            if len(components) > 1 or (components and components[0].name != LINE):
                continue  # set on Fee structures, line by line: not ours to flatten
            FeeComponent.objects.update_or_create(
                fee_structure=structure, name=LINE,
                defaults={
                    "amount": amounts[klass.pk], "branch": klass.branch,
                    "school_id": klass.school_id,
                },
            )
            saved += 1
        return saved
