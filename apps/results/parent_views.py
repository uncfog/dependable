"""Results in the parent app, at /parents/results/.

Parents have no accounts (see :mod:`apps.parents.views`). A child's results are
found the same way their fees are: by the pay code on the fee slip, typed under
the same rate limits, or because the parent already found the child on this
visit to pay. Only that child's published results show, nothing about any other.

**Holding a result for fees.** Where the school has switched it on, a published
result whose child still owes more than the school allows shows as ready but
locked, with the balance and a way to pay. It opens by itself once the payment is
confirmed by the school; money reported but not yet checked does not unlock it.
"""

from __future__ import annotations

from django.db.models import Q
from django.http import Http404
from django.shortcuts import redirect

from apps.core import modules
from apps.core.roles import Role
from apps.core.tenancy import scope_to
from apps.fees.models import StudentTermEnrolment, Term
from apps.parents import services as parent_services
from apps.parents.views import ParentPage, add_to_basket, basket, look_up_code, naira
from apps.schools.models import SchoolStatus
from apps.students.models import Student, StudentStatus

from . import cards, pdf
from .models import ClassResult, ResultStatus
from .views import pdf_response

#: Children whose pay code was typed on the results page this visit.
RESULTS_KEY = "parent_results"
MAX_CHILDREN = 8
MODULE = "results"


def school_shows_results(school) -> bool:
    return (
        school.status in {SchoolStatus.ACTIVE, SchoolStatus.TRIALING}
        and MODULE in modules.enabled_for_school(school.pk)
    )


def children(request) -> list[Student]:
    """The children this visit may see results for, in the order they were found."""
    ids = list(request.session.get(RESULTS_KEY) or [])
    _, in_basket = basket(request)
    ids += [s.pk for s in in_basket if s.pk not in ids]
    found = {
        s.pk: s
        for s in Student.all_objects.filter(pk__in=ids, status=StudentStatus.ACTIVE)
        .select_related("school", "school_class", "branch")
    }
    return [found[pk] for pk in ids if pk in found and school_shows_results(found[pk].school)]


def published_for(student) -> list[ClassResult]:
    """Every published result this child was in the class for, newest first."""
    pairs = Q(pk__in=[])
    for term_id, class_id in StudentTermEnrolment.all_objects.filter(
        student=student
    ).values_list("term_id", "school_class_id"):
        pairs |= Q(term_id=term_id, school_class_id=class_id)
    current = Term.all_objects.filter(branch_id=student.branch_id, is_current=True).first()
    if current is not None and student.school_class_id:
        pairs |= Q(term_id=current.pk, school_class_id=student.school_class_id)
    rows = ClassResult.all_objects.filter(pairs, status=ResultStatus.PUBLISHED).select_related(
        "term", "school_class"
    )
    return sorted(rows, key=lambda r: r.term.sort_key, reverse=True)


def _child(request, student_pk) -> Student:
    student = next((s for s in children(request) if s.pk == student_pk), None)
    if student is None:
        raise Http404("Find your child with their pay code first.")
    return student


def _result(student, term_pk) -> ClassResult:
    result = next((r for r in published_for(student) if r.term_id == term_pk), None)
    if result is None:
        raise Http404("That result is not published.")
    return result


def _card_and_hold(student, result):
    with scope_to(school_id=student.school_id, role=Role.SCHOOL_OWNER):
        sheet = cards.class_cards(result.school_class, result.term)
        card = sheet.card_for(student.pk)
        owed = cards.owed_by_student([student]).get(student.pk)
    if card is None:
        raise Http404
    settings = sheet.marking.settings
    return sheet, card, owed, cards.is_held(owed, settings)


class ParentResultsView(ParentPage):
    """Pick the child, or type their pay code; then their published results."""

    template_name = "results/parent_list.html"
    page_title = "Check your child's result"

    def _context(self, request, **extra):
        rows = [{"student": s, "results": published_for(s)} for s in children(request)]
        return {"rows": rows, **extra}

    def get(self, request):
        return self.render(request, self._context(request))

    def post(self, request):
        code = request.POST.get("code", "")[:40]
        student, error, status = look_up_code(request, code)
        if student is not None and not school_shows_results(student.school):
            student, error, status = None, (
                f"{student.school.name} does not share results through the parent app yet. "
                "Please ask the school office."
            ), 409
        if student is None:
            return self.render(request, self._context(request, error=error, typed=code), status=status)
        ids = [i for i in (request.session.get(RESULTS_KEY) or []) if i != student.pk]
        request.session[RESULTS_KEY] = (ids + [student.pk])[-MAX_CHILDREN:]
        return redirect("parents:results")


class ParentResultView(ParentPage):
    """One child's result for one term, or the note that it is held for fees."""

    template_name = "results/parent_result.html"
    page_title = "Result"

    def get(self, request, student_pk, term_pk):
        student = _child(request, student_pk)
        result = _result(student, term_pk)
        sheet, card, owed, held = _card_and_hold(student, result)
        return self.render(request, {
            "student": student,
            "result": result,
            "sheet": sheet,
            "card": None if held else card,
            "settings": sheet.marking.settings,
            "held": held,
            "owed": owed,
            "owed_text": naira(owed),
            "can_pay_here": parent_services.school_takes_parents(student.school),
        })

    def post(self, request, student_pk, term_pk):
        student = _child(request, student_pk)
        _result(student, term_pk)
        if not parent_services.school_takes_parents(student.school):
            return redirect("parents:result", student_pk=student.pk, term_pk=term_pk)
        add_to_basket(request, student)
        return redirect("parents:pay")


class ParentResultPdfView(ParentPage):
    def get(self, request, student_pk, term_pk):
        student = _child(request, student_pk)
        result = _result(student, term_pk)
        sheet, card, owed, held = _card_and_hold(student, result)
        if held:
            return redirect("parents:result", student_pk=student.pk, term_pk=term_pk)
        content = pdf.render(sheet, [card], owed={student.pk: owed})
        return pdf_response(content, f"{student.first_name}-{result.term.academic_year.replace('/', '-')}-result.pdf")
