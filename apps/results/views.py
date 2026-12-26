"""The staff side of results: the class list, score sheets, report cards, publishing
and the school's settings for how its cards look.

Nothing here filters by school or branch by hand. ``Class.objects`` and
``Term.objects`` are tenant-scoped, so a class or term from another school or
campus is a 404 before any mark is read, and every mark, report and result below
is reached through that class and term.
"""

from __future__ import annotations

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from django.views.generic import TemplateView, View

from apps.academics.models import Class, Subject
from apps.core.permissions import Capability, CapabilityRequiredMixin, has_capability
from apps.fees.models import Term
from apps.schools.models import School

from . import cards, pdf
from .access import Access
from .forms import (
    ClassResultForm,
    ResultSettingsForm,
    columns_text,
    parse_bands,
    parse_columns,
    parse_mark,
)
from .models import (
    RATINGS,
    UploadStatus,
    ClassResult,
    GradeBand,
    ResultStatus,
    Score,
    ScoreGroup,
    StudentReport,
)


class ReadResultsMixin(CapabilityRequiredMixin):
    capability = Capability.VIEW_RESULTS


class ManageResultsMixin(CapabilityRequiredMixin):
    capability = Capability.MANAGE_RESULTS


def class_and_term(class_pk, term_pk, access: Access | None = None):
    klass = get_object_or_404(Class.objects.select_related("branch"), pk=class_pk)
    term = get_object_or_404(Term.objects, pk=term_pk, branch_id=klass.branch_id)
    if access is not None and not access.can_open(klass):
        # A teacher asking for a class they were not given: as if it did not exist.
        raise Http404
    return klass, term


class ClassMixin:
    """Resolves the class and term from the URL, for an account that may open them."""

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            self.access = Access(request.user)
            self.klass, self.term = class_and_term(kwargs["class_pk"], kwargs["term_pk"], self.access)
        return super().dispatch(request, *args, **kwargs)


def result_for(klass, term) -> ClassResult:
    result = ClassResult.all_objects.filter(school_class=klass, term=term).first()
    return result or ClassResult(branch=klass.branch, school=klass.school, school_class=klass, term=term)


def may_manage(request) -> bool:
    return has_capability(request.user, Capability.MANAGE_RESULTS)


def ready_to_publish(request) -> list:
    """Classes whose results are complete and waiting on a publish decision --
    the same rows, the same "ready" state and the same current-term pairing as
    :class:`ResultsIndexView`, just filtered down to that one state.

    Read by ``core.views.pending_approvals`` for the phone home's combined
    approvals count and list; nothing here is a second way to publish --
    that stays the class screen's own "publish" action, above.
    """
    if not has_capability(request.user, Capability.MANAGE_RESULTS):
        return []
    access = Access(request.user)
    classes = access.classes(Class.objects.filter(is_active=True).select_related("branch"))
    current = {t.branch_id: t for t in Term.objects.filter(is_current=True)}
    pairs = [(k, current[k.branch_id]) for k in classes if k.branch_id in current]
    return [row for row in cards.overview(pairs) if row.state == "ready"]


# ===========================================================================
# Results: every class
# ===========================================================================


class ResultsIndexView(ReadResultsMixin, TemplateView):
    template_name = "results/index.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        terms = list(Term.objects.select_related("branch").order_by("-academic_year", "sequence"))
        chosen = None
        picked = self.request.GET.get("term", "")
        if picked.isdigit():
            chosen = next((t for t in terms if t.pk == int(picked)), None)
        access = Access(self.request.user)
        classes = access.classes(Class.objects.filter(is_active=True).select_related("branch"))
        if chosen is not None:
            pairs = [(k, chosen) for k in classes.filter(branch_id=chosen.branch_id)]
        else:
            current = {t.branch_id: t for t in terms if t.is_current}
            pairs = [(k, current[k.branch_id]) for k in classes if k.branch_id in current]
        rows = cards.overview(pairs)
        many_campuses = len({k.branch_id for k, _ in pairs}) > 1
        complete = sum(r.complete for r in rows)
        size = sum(r.students * r.subjects for r in rows)
        context.update({
            "page_title": "My classes" if access.is_teacher else "Results",
            "is_teacher": access.is_teacher,
            "rows": rows,
            "terms": terms,
            "chosen": chosen,
            "has_term": bool(pairs) or chosen is not None or any(t.is_current for t in terms),
            "many_campuses": many_campuses,
            "percent": int(complete * 100 / size) if size else 0,
            "ready": sum(1 for r in rows if r.state == "ready"),
            "started": sum(1 for r in rows if r.state in ("started", "not_started")),
            "published": sum(1 for r in rows if r.state == "published"),
            "can_set_up": may_manage(self.request) and self.request.user.school_id is not None,
        })
        return context


# ===========================================================================
# One class
# ===========================================================================


class ClassResultView(ReadResultsMixin, ClassMixin, TemplateView):
    template_name = "results/class.html"

    def get_context_data(self, form=None, **kwargs):
        context = super().get_context_data(**kwargs)
        sheet = cards.class_cards(self.klass, self.term)
        result = sheet.result or result_for(self.klass, self.term)
        settings = sheet.marking.settings
        owed = (cards.owed_by_student([c.student for c in sheet.cards])
                if settings.hold_for_fees and self.access.sees_fees else {})
        students = [
            {
                "card": card,
                "owed": owed.get(card.student.pk),
                "held": cards.is_held(owed.get(card.student.pk), settings) if owed else False,
            }
            for card in sorted(sheet.cards, key=lambda c: (c.position or 10**6, c.student.last_name))
        ]
        progress = sheet.subject_progress()
        for row in progress:
            row["can_mark"] = self.access.can_mark(self.klass, row["subject"])
        missing = sum(1 for row in progress if not row["complete"])
        context.update({
            "page_title": f"{self.klass.display_name} results",
            "klass": self.klass,
            "term": self.term,
            "result": result,
            "sheet": sheet,
            "progress": progress,
            "students": students,
            "sees_fees": self.access.sees_fees,
            "held_count": sum(1 for s in students if s["held"]),
            "missing": missing,
            "settings": settings,
            "form": form or ClassResultForm(instance=result),
            "can_manage": may_manage(self.request),
        })
        return context

    def post(self, request, *args, **kwargs):
        if not may_manage(request):
            raise Http404
        result = ClassResult.all_objects.filter(school_class=self.klass, term=self.term).first()
        if result is None:
            result = ClassResult(branch=self.klass.branch, school_class=self.klass, term=self.term)
        action = request.POST.get("action", "save")
        if action == "save":
            form = ClassResultForm(request.POST, instance=result)
            if not form.is_valid():
                return self.render_to_response(self.get_context_data(form=form))
            form.save()
            messages.success(request, "Saved.")
        elif action == "publish":
            result.status = ResultStatus.PUBLISHED
            result.published_at = timezone.now()
            result.published_by = request.user
            result.save()
            messages.success(
                request,
                f"{self.klass.display_name} results are published. Parents can see them "
                "in the parent app with their child's pay code.",
            )
        elif action == "unpublish":
            if result.pk:
                result.status = ResultStatus.DRAFT
                result.save()
            messages.success(request, "Results taken back. Parents can no longer see them.")
        return redirect(here(self.klass, self.term))


def here(klass, term) -> str:
    return reverse("results:class", args=[klass.pk, term.pk])


# ===========================================================================
# Entering marks: one subject, the whole class
# ===========================================================================


class ScoreSheetView(ReadResultsMixin, TemplateView):
    template_name = "results/scores.html"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            self.access = Access(request.user)
            self.klass, self.term = class_and_term(kwargs["class_pk"], kwargs["term_pk"], self.access)
            self.subject = get_object_or_404(
                Subject.objects, pk=kwargs["subject_pk"], classes=self.klass
            )
            self.can_mark = self.access.can_mark(self.klass, self.subject)
        return super().dispatch(request, *args, **kwargs)

    def rows(self, typed=None, errors=None):
        sheet = cards.class_cards(self.klass, self.term, year=False)
        group = sheet.marking.group_for(self.subject)
        columns = group.columns if group else []
        rows = []
        for card in sheet.cards:
            line = next((l for l in card.lines if l.subject.pk == self.subject.pk), None)
            values = []
            for index in range(len(columns)):
                key = f"m-{card.student.pk}-{index}"
                if typed is not None:
                    value = typed.get(key, "")
                else:
                    mark = line.marks[index] if line else None
                    value = cards.show_number(mark) if mark is not None else ""
                values.append({
                    "name": key, "value": value, "max": columns[index]["max"],
                    "label": columns[index]["label"],
                    "error": (errors or {}).get(key, ""),
                })
            rows.append({"card": card, "line": line, "values": values})
        return sheet, group, columns, rows

    def upload(self):
        """The upload these marks were read from (``?upload=`` or the posted field)."""
        from .models import ScoreUpload

        pk = self.request.GET.get("upload") or self.request.POST.get("upload") or ""
        if not pk.isdigit() or not self.can_mark:
            return None
        return ScoreUpload.objects.filter(
            pk=int(pk), school_class=self.klass, term=self.term, subject=self.subject,
            status=UploadStatus.READY,
        ).first()

    def from_upload(self, upload, columns):
        """The sheet's boxes, filled from ``upload`` over the marks already saved."""
        sheet = cards.class_cards(self.klass, self.term, year=False)
        typed, read, unsure = {}, set(), set()
        found = upload.matched()
        flagged = {row["student"] for row in upload.rows if row.get("student") and row.get("unsure")}
        for card in sheet.cards:
            line = next((l for l in card.lines if l.subject.pk == self.subject.pk), None)
            marks = found.get(card.student.pk)
            for index in range(len(columns)):
                key = f"m-{card.student.pk}-{index}"
                value = marks[index] if marks and index < len(marks) else None
                if value not in (None, ""):
                    typed[key] = str(value)
                    read.add(key)
                    if card.student.pk in flagged:
                        unsure.add(key)
                else:
                    saved = line.marks[index] if line and index < len(line.marks) else None
                    typed[key] = cards.show_number(saved) if saved is not None else ""
        return typed, read, unsure

    def get_context_data(self, typed=None, errors=None, **kwargs):
        context = super().get_context_data(**kwargs)
        upload = self.upload()
        read, unsure = set(), set()
        if upload is not None and typed is None:
            group = cards.Marking(self.klass.school_id).group_for(self.subject)
            typed, read, unsure = self.from_upload(upload, group.columns if group else [])
        sheet, group, columns, rows = self.rows(typed, errors)
        for row in rows:
            for value in row["values"]:
                value["read"] = value["name"] in read
                value["unsure"] = value["name"] in unsure
        context.update({
            "page_title": f"{self.subject.name} · {self.klass.display_name}",
            "klass": self.klass,
            "term": self.term,
            "subject": self.subject,
            "group": group,
            "columns": columns,
            "rows": rows,
            "errors": errors or {},
            "missing": sum(1 for r in rows if not (r["line"] and r["line"].complete)),
            "published": bool(sheet.result and sheet.result.is_published),
            "can_manage": self.can_mark,
            "upload": upload,
            "unmatched": upload.unmatched() if upload else [],
            "read_count": len({k.rsplit("-", 1)[0] for k in read}),
        })
        return context

    def post(self, request, *args, **kwargs):
        if not self.can_mark:
            raise Http404
        sheet = cards.class_cards(self.klass, self.term)
        group = sheet.marking.group_for(self.subject)
        if group is None:
            raise Http404
        columns = group.columns
        typed, errors, wanted = {}, {}, {}
        for card in sheet.cards:
            marks = []
            for index, column in enumerate(columns):
                key = f"m-{card.student.pk}-{index}"
                value = request.POST.get(key, "")[:8]
                typed[key] = value
                try:
                    marks.append(parse_mark(value, int(column["max"])))
                except ValidationError as error:
                    errors[key] = error.messages[0]
                    marks.append(None)
            wanted[card.student.pk] = marks
        if errors:
            messages.error(request, "Some marks need fixing. They're marked in red.")
            return self.render_to_response(self.get_context_data(typed=typed, errors=errors), status=400)

        saved = {
            s.student_id: s
            for s in Score.all_objects.filter(term=self.term, subject=self.subject,
                                              student_id__in=list(wanted))
        }
        with transaction.atomic():
            for student_id, marks in wanted.items():
                stored = [str(m) if m is not None else None for m in marks]
                row = saved.get(student_id)
                if all(m is None for m in marks):
                    if row is not None:
                        row.delete()
                    continue
                if row is None:
                    Score.all_objects.create(
                        branch=self.klass.branch, school_id=self.klass.school_id,
                        student_id=student_id, term=self.term, subject=self.subject,
                        marks=stored, entered_by=request.user,
                    )
                elif row.marks != stored:
                    row.marks = stored
                    row.entered_by = request.user
                    row.save(update_fields=["marks", "entered_by", "updated_at"])
        upload = self.upload()
        if upload is not None:
            upload.status = UploadStatus.SAVED
            upload.save(update_fields=["status", "updated_at"])
        messages.success(request, f"{self.subject.name} marks saved.")
        if request.POST.get("next") == "class":
            return redirect(here(self.klass, self.term))
        return redirect(reverse("results:scores", args=[self.klass.pk, self.term.pk, self.subject.pk]))


# ===========================================================================
# One child's card
# ===========================================================================


class ReportCardView(ReadResultsMixin, TemplateView):
    template_name = "results/report.html"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            self.access = Access(request.user)
            self.klass, self.term = class_and_term(kwargs["class_pk"], kwargs["term_pk"], self.access)
            self.sheet = cards.class_cards(self.klass, self.term)
            self.card = self.sheet.card_for(kwargs["student_pk"])
            if self.card is None:
                raise Http404("That child is not in this class for this term.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, errors=None, **kwargs):
        context = super().get_context_data(**kwargs)
        settings = self.sheet.marking.settings
        report = self.card.report
        ratings = (report.ratings if report else {}) or {}
        ids = [c.student.pk for c in self.sheet.cards]
        index = ids.index(self.card.student.pk)
        owed = (cards.owed_by_student([self.card.student]).get(self.card.student.pk)
                if self.access.sees_fees else None)
        context.update({
            "page_title": self.card.student.full_name,
            "klass": self.klass,
            "term": self.term,
            "sheet": self.sheet,
            "card": self.card,
            "report": report,
            "settings": settings,
            "result": self.sheet.result,
            "traits": [{"name": t, "value": ratings.get(t, ""), "index": i}
                       for i, t in enumerate(settings.trait_list)],
            "skills": [{"name": t, "value": ratings.get(t, ""), "index": i}
                       for i, t in enumerate(settings.skill_list)],
            "ratings": RATINGS,
            "suggestions": cards.suggestions_for(self.card.average),
            "owed": owed,
            "held": cards.is_held(owed, settings),
            "previous": self.sheet.cards[index - 1].student.pk if index > 0 else None,
            "next": self.sheet.cards[index + 1].student.pk if index + 1 < len(ids) else None,
            "position_in_list": index + 1,
            "list_size": len(ids),
            "errors": errors or {},
            "can_manage": self.access.can_edit_report(self.klass),
            "can_head": self.access.manage,
        })
        return context

    def post(self, request, *args, **kwargs):
        if not self.access.can_edit_report(self.klass):
            raise Http404
        settings = self.sheet.marking.settings
        errors = {}
        present = request.POST.get("days_present", "").strip()
        days = None
        if present:
            if not present.isdigit() or int(present) > 366:
                errors["days_present"] = "Enter the number of days, like 120."
            else:
                days = int(present)
                opened = self.sheet.result.days_opened if self.sheet.result else None
                if opened and days > opened:
                    errors["days_present"] = f"School opened {opened} days this term."
        ratings = {}
        for prefix, names in (("trait", settings.trait_list), ("skill", settings.skill_list)):
            for i, name in enumerate(names):
                value = request.POST.get(f"{prefix}-{i}", "")
                if value in RATINGS:
                    ratings[name] = value
        if errors:
            return self.render_to_response(self.get_context_data(errors=errors), status=400)
        report = self.card.report or StudentReport(
            branch=self.klass.branch, school_id=self.klass.school_id,
            student=self.card.student, term=self.term,
        )
        report.days_present = days
        # Ratings for traits the school no longer uses are kept, so turning a list
        # back on does not lose what was given.
        report.ratings = {**(report.ratings or {}), **ratings}
        # The head's comment and the counsellor's remark are the school's, not the
        # class teacher's: a teacher's save leaves them as they were.
        fields = ("class_teacher_comment", "head_comment", "counsellor_remark") if self.access.manage \
            else ("class_teacher_comment",)
        for field in fields:
            setattr(report, field, request.POST.get(field, "").strip()[:600])
        report.save()
        messages.success(request, f"{self.card.student.first_name}'s report saved.")
        target = request.POST.get("go")
        if target == "next" and request.POST.get("next_pk", "").isdigit():
            return redirect(reverse("results:report", args=[self.klass.pk, self.term.pk, int(request.POST["next_pk"])]))
        return redirect(reverse("results:report", args=[self.klass.pk, self.term.pk, self.card.student.pk]))


# ===========================================================================
# PDFs
# ===========================================================================


def pdf_response(content: bytes, filename: str) -> HttpResponse:
    response = HttpResponse(content, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


class ReportPdfView(ReadResultsMixin, View):
    def get(self, request, class_pk, term_pk, student_pk):
        access = Access(request.user)
        klass, term = class_and_term(class_pk, term_pk, access)
        sheet = cards.class_cards(klass, term)
        card = sheet.card_for(student_pk)
        if card is None:
            raise Http404
        owed = cards.owed_by_student([card.student]) if access.sees_fees else {}
        content = pdf.render(sheet, [card], owed=owed)
        name = slugify(f"{card.student.full_name} {term.name}") or "report"
        return pdf_response(content, f"{name}.pdf")


class ClassPdfView(ReadResultsMixin, View):
    def get(self, request, class_pk, term_pk):
        access = Access(request.user)
        klass, term = class_and_term(class_pk, term_pk, access)
        sheet = cards.class_cards(klass, term)
        owed = cards.owed_by_student([c.student for c in sheet.cards]) if access.sees_fees else {}
        content = pdf.render(sheet, sheet.cards, owed=owed)
        name = slugify(f"{klass.display_name} {term.name} results") or "results"
        return pdf_response(content, f"{name}.pdf")


# ===========================================================================
# How the school's cards look
# ===========================================================================

#: Blank rows offered on the settings page for a new scoring group.
SPARE_GROUPS = 1
SPARE_BANDS = 2


class ResultSettingsView(ManageResultsMixin, TemplateView):
    template_name = "results/settings.html"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            school_id = getattr(request.user, "school_id", None)
            if school_id is None:
                raise Http404("Open a school's results from the school's own account.")
            self.school = get_object_or_404(School.all_objects, pk=school_id)
            self.settings = cards.settings_for(school_id)
        return super().dispatch(request, *args, **kwargs)

    def subjects(self):
        rows = list(Subject.objects.filter(is_active=True).select_related("branch").order_by("name"))
        many = len({s.branch_id for s in rows}) > 1
        return rows, many

    def get_context_data(self, form=None, groups=None, bands=None, error="", **kwargs):
        context = super().get_context_data(**kwargs)
        subjects, many = self.subjects()
        if groups is None:
            groups = [
                {"id": g.pk, "name": g.name, "columns": columns_text(g.columns),
                 "subjects": {s.pk for s in g.subjects.all()}}
                for g in cards.groups_for(self.school.pk)
            ]
        groups = groups + [{"id": "", "name": "", "columns": "", "subjects": set()}
                           for _ in range(SPARE_GROUPS)]
        if bands is None:
            bands = [
                {"minimum": b.minimum, "remark": b.remark, "letter": b.letter}
                for b in cards.bands_for(self.school.pk)
            ]
        bands = bands + [{"minimum": "", "remark": "", "letter": ""} for _ in range(SPARE_BANDS)]
        context.update({
            "page_title": "How your results look",
            "form": form or ResultSettingsForm(instance=self.settings),
            "groups": groups,
            "bands": bands,
            "subjects": subjects,
            "many_campuses": many,
            "error": error,
        })
        return context

    def post(self, request, *args, **kwargs):
        form = ResultSettingsForm(request.POST, instance=self.settings)
        subject_ids = {s.pk for s in Subject.objects.filter(is_active=True)}
        ids = request.POST.getlist("group_id")
        names = request.POST.getlist("group_name")
        texts = request.POST.getlist("group_columns")
        typed_groups, groups, error = [], [], ""
        for index, (gid, name, text) in enumerate(zip(ids, names, texts)):
            chosen = {
                int(v) for v in request.POST.getlist(f"group_subjects_{index}")
                if v.isdigit() and int(v) in subject_ids
            }
            name, text = name.strip()[:60], text.strip()
            if not name and not text:
                continue
            typed_groups.append({"id": gid, "name": name, "columns": text, "subjects": chosen})
            try:
                columns = parse_columns(text)
            except ValidationError as problem:
                error = error or f"{name or 'A scoring group'}: {problem.messages[0]}"
                continue
            groups.append((gid, name or "Subjects", columns, chosen))
        if not groups and not error:
            error = "Keep at least one scoring group."
        bands, band_rows = [], [
            {"minimum": m, "remark": r, "letter": letter}
            for m, r, letter in zip(request.POST.getlist("band_min"), request.POST.getlist("band_remark"),
                                    request.POST.getlist("band_letter"))
            if (m.strip() or r.strip() or letter.strip())
        ]
        try:
            bands = parse_bands(
                request.POST.getlist("band_min"), request.POST.getlist("band_remark"),
                request.POST.getlist("band_letter"),
            )
        except ValidationError as problem:
            error = error or problem.messages[0]
        if error or not form.is_valid():
            return self.render_to_response(self.get_context_data(
                form=form, groups=typed_groups, bands=band_rows,
                error=error or "Check the settings marked below.",
            ), status=400)

        school_id = self.school.pk
        with transaction.atomic():
            form.save()
            existing = {str(g.pk): g for g in ScoreGroup.all_objects.filter(school_id=school_id)}
            kept = []
            for order, (gid, name, columns, chosen) in enumerate(groups):
                group = existing.get(gid) or ScoreGroup(school_id=school_id)
                group.name, group.columns, group.order = name, columns, order
                group.is_default = order == 0
                group.save()
                group.subjects.set(chosen)
                kept.append(group.pk)
            ScoreGroup.all_objects.filter(school_id=school_id).exclude(pk__in=kept).delete()
            GradeBand.all_objects.filter(school_id=school_id).delete()
            GradeBand.all_objects.bulk_create([
                GradeBand(school_id=school_id, minimum=m, remark=r, letter=letter)
                for m, r, letter in bands
            ])
        messages.success(request, "Saved. Every report card now follows these settings.")
        return redirect("results:settings")


# ===========================================================================
# Teachers: who marks which class
# ===========================================================================


def teachers_for(user):
    """The teacher accounts this owner or principal may give classes to."""
    from django.contrib.auth import get_user_model

    from apps.core.roles import Role

    if getattr(user, "school_id", None) is None:
        return get_user_model().objects.none()
    people = get_user_model().objects.filter(
        school_id=user.school_id, role=Role.TEACHER, is_active=True,
    ).select_related("branch")
    if user.role == Role.PRINCIPAL and user.branch_id:
        people = people.filter(branch_id=user.branch_id)
    return people.order_by("first_name", "last_name", "username")


class TeachersView(ManageResultsMixin, TemplateView):
    template_name = "results/teachers.html"

    def get_context_data(self, **kwargs):
        from .models import TeachingAssignment

        context = super().get_context_data(**kwargs)
        people = list(teachers_for(self.request.user))
        given: dict[int, list] = {}
        for a in TeachingAssignment.objects.filter(teacher__in=people).select_related(
            "school_class", "subject"
        ).order_by("school_class__level", "school_class__year_in_level", "school_class__name"):
            given.setdefault(a.teacher_id, []).append(a)
        context.update({
            "page_title": "Teachers",
            "rows": [{"person": p, "given": given.get(p.pk, [])} for p in people],
            "can_invite": has_capability(self.request.user, Capability.MANAGE_STAFF),
        })
        return context


class TeacherView(ManageResultsMixin, TemplateView):
    template_name = "results/teacher.html"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            self.person = get_object_or_404(teachers_for(request.user), pk=kwargs["user_pk"])
        return super().dispatch(request, *args, **kwargs)

    def classes(self):
        return list(
            Class.objects.filter(is_active=True, branch_id=self.person.branch_id)
            .prefetch_related("subjects")
            .order_by("level", "year_in_level", "name")
        )

    def get_context_data(self, **kwargs):
        from .models import TeachingAssignment

        context = super().get_context_data(**kwargs)
        mine = set(
            TeachingAssignment.objects.filter(teacher=self.person)
            .values_list("school_class_id", "subject_id")
        )
        rows = []
        for klass in self.classes():
            subjects = [
                {"subject": s, "checked": (klass.pk, s.pk) in mine}
                for s in klass.subjects.all() if s.is_active
            ]
            rows.append({
                "klass": klass,
                "class_teacher": (klass.pk, None) in mine,
                "subjects": subjects,
                "some_subjects": any(s["checked"] for s in subjects),
            })
        context.update({
            "page_title": self.person.get_full_name() or self.person.username,
            "person": self.person,
            "rows": rows,
        })
        return context

    def post(self, request, *args, **kwargs):
        from .models import TeachingAssignment

        wanted = set()
        for klass in self.classes():
            if request.POST.get(f"ct-{klass.pk}"):
                wanted.add((klass.pk, None))
            subject_ids = {s.pk for s in klass.subjects.all() if s.is_active}
            for value in request.POST.getlist(f"sub-{klass.pk}"):
                if value.isdigit() and int(value) in subject_ids:
                    wanted.add((klass.pk, int(value)))
        current = {
            (a.school_class_id, a.subject_id): a
            for a in TeachingAssignment.objects.filter(teacher=self.person)
        }
        with transaction.atomic():
            for key, assignment in current.items():
                if key not in wanted:
                    assignment.delete()
            for class_id, subject_id in wanted - set(current):
                TeachingAssignment.all_objects.create(
                    branch_id=self.person.branch_id, school_id=self.person.school_id,
                    teacher=self.person, school_class_id=class_id, subject_id=subject_id,
                )
        messages.success(request, f"Saved {self.person.first_name or self.person.username}'s classes.")
        return redirect(reverse("results:teachers"))


# ===========================================================================
# Marks from a spreadsheet or a photo
# ===========================================================================


class SubjectMixin:
    """Class, term and subject from the URL, for an account that may mark it."""

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            access = Access(request.user)
            self.klass, self.term = class_and_term(kwargs["class_pk"], kwargs["term_pk"], access)
            self.subject = get_object_or_404(Subject.objects, pk=kwargs["subject_pk"], classes=self.klass)
            if not access.can_mark(self.klass, self.subject):
                raise Http404
            self.group = cards.Marking(self.klass.school_id).group_for(self.subject)
            if self.group is None:
                raise Http404
        return super().dispatch(request, *args, **kwargs)

    def sheet_url(self, upload=None) -> str:
        url = reverse("results:scores", args=[self.klass.pk, self.term.pk, self.subject.pk])
        return f"{url}?upload={upload.pk}" if upload else url


class ScoreUploadView(ReadResultsMixin, SubjectMixin, TemplateView):
    template_name = "results/upload.html"

    def get_context_data(self, error="", **kwargs):
        from . import uploads

        context = super().get_context_data(**kwargs)
        context.update({
            "page_title": f"Upload {self.subject.name} marks",
            "klass": self.klass,
            "term": self.term,
            "subject": self.subject,
            "columns": self.group.columns,
            "photos_on": uploads.photos_on(),
            "error": error,
        })
        return context

    def post(self, request, *args, **kwargs):
        import os

        from . import uploads
        from .models import ScoreUpload, UploadKind

        kind = request.POST.get("kind")
        upload_file = request.FILES.get("file")
        allowed = uploads.SPREADSHEET_TYPES if kind == UploadKind.SPREADSHEET else uploads.PHOTO_TYPES
        if kind not in UploadKind.values or upload_file is None:
            return self.render_to_response(self.get_context_data(error="Choose a file first."), status=400)
        if kind == UploadKind.PHOTO and not uploads.photos_on():
            raise Http404
        ext = os.path.splitext(upload_file.name or "")[1].lower()
        if ext not in allowed:
            names = ", ".join(sorted(e.lstrip(".") for e in allowed))
            return self.render_to_response(self.get_context_data(
                error=f"{upload_file.name} can't be used. These kinds can: {names}."), status=400)
        if upload_file.size > uploads.MAX_BYTES:
            return self.render_to_response(self.get_context_data(
                error=f"That file is {upload_file.size / 1_048_576:.1f} MB. The limit is 15 MB."), status=400)
        record = ScoreUpload(
            branch=self.klass.branch, school_id=self.klass.school_id, school_class=self.klass,
            term=self.term, subject=self.subject, kind=kind, content_type=allowed[ext],
            created_by=request.user,
        )
        if kind == UploadKind.SPREADSHEET:
            sheet = cards.class_cards(self.klass, self.term, year=False)
            try:
                read = uploads.read_spreadsheet(upload_file.read(), ext, self.group.columns)
            except uploads.UploadError as problem:
                return self.render_to_response(self.get_context_data(error=str(problem)), status=400)
            record.rows = uploads.rows_from(read, [c.student for c in sheet.cards])
            record.status = UploadStatus.READY
            record.save()
            return redirect(self.sheet_url(record))
        record.file = upload_file
        record.save()
        uploads.start(record)
        return redirect(reverse("results:upload_wait", args=[self.klass.pk, self.term.pk, self.subject.pk, record.pk]))


class UploadTemplateView(ReadResultsMixin, SubjectMixin, View):
    def get(self, request, *args, **kwargs):
        from . import uploads

        sheet = cards.class_cards(self.klass, self.term, year=False)
        content = uploads.template_workbook(sheet, self.group, self.subject)
        name = slugify(f"{self.klass.display_name} {self.subject.name} marks") or "marks"
        response = HttpResponse(
            content, content_type=uploads.SPREADSHEET_TYPES[".xlsx"],
        )
        response["Content-Disposition"] = f'attachment; filename="{name}.xlsx"'
        return response


class UploadWaitView(ReadResultsMixin, SubjectMixin, TemplateView):
    """While a photo is read. The page reloads itself until it is ready."""

    template_name = "results/upload_wait.html"

    def get(self, request, *args, **kwargs):
        from . import uploads
        from .models import ScoreUpload

        self.record = get_object_or_404(
            ScoreUpload.objects, pk=kwargs["upload_pk"], school_class=self.klass,
            term=self.term, subject=self.subject,
        )
        if self.record.status == UploadStatus.READY:
            return redirect(self.sheet_url(self.record))
        if self.record.status == UploadStatus.READING:
            uploads.start(self.record)  # carries on after a restart; a no-op while held
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update({
            "page_title": f"Reading {self.subject.name} marks",
            "record": self.record,
            "klass": self.klass,
            "term": self.term,
            "subject": self.subject,
        })
        return context
