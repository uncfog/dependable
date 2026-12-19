"""Report cards, worked out from the marks rather than stored.

:func:`class_cards` reads one class's marks, reports and the school's settings in
a fixed handful of queries and returns a card per child: each subject's total and
remark, the marks obtained, the average and the position. A changed grade band
or column re-marks every card, because nothing derived is ever saved.

Rules, as schools apply them on paper:

* A subject's total is the sum of its column marks. Its remark comes from the
  percentage, so a subject marked out of 50 gets the same remark as one out of
  100 at the same standard.
* Only subjects with at least one mark count towards a child's marks obtained.
  A subject nobody has marked yet is not a zero.
* The average is marks obtained over marks possible, as a percentage.
* Position is by average, highest first; children on the same average share it
  ("2nd, 2nd, 4th"). Children with no marks at all are not ranked.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Q

from apps.academics.models import Subject
from apps.fees.models import StudentTermEnrolment, Term, TermSequence
from apps.students.models import Student, StudentStatus

from .models import (
    DEFAULT_BANDS,
    DEFAULT_COLUMNS,
    ClassResult,
    GradeBand,
    RemarkStyle,
    ResultSettings,
    Score,
    ScoreGroup,
    StudentReport,
)

ZERO = Decimal("0")
HUNDRED = Decimal("100")


# ===========================================================================
# The school's settings
# ===========================================================================


def settings_for(school_id) -> ResultSettings:
    """The school's result settings, made with the defaults the first time."""
    found = ResultSettings.all_objects.filter(school_id=school_id).first()
    if found is not None:
        return found
    with transaction.atomic():
        found, created = ResultSettings.all_objects.get_or_create(school_id=school_id)
        if created:
            if not ScoreGroup.all_objects.filter(school_id=school_id).exists():
                ScoreGroup.all_objects.create(
                    school_id=school_id, name="Main subjects",
                    columns=[dict(c) for c in DEFAULT_COLUMNS], is_default=True,
                )
            if not GradeBand.all_objects.filter(school_id=school_id).exists():
                GradeBand.all_objects.bulk_create([
                    GradeBand(school_id=school_id, minimum=m, remark=r, letter=letter)
                    for m, r, letter in DEFAULT_BANDS
                ])
    return found


def groups_for(school_id) -> list[ScoreGroup]:
    groups = list(
        ScoreGroup.all_objects.filter(school_id=school_id).prefetch_related("subjects")
    )
    if groups and not any(g.is_default for g in groups):
        groups[0].is_default = True
    return groups


def bands_for(school_id) -> list[GradeBand]:
    return list(GradeBand.all_objects.filter(school_id=school_id).order_by("-minimum"))


class Marking:
    """Which group marks each subject, and the bands remarks come from."""

    def __init__(self, school_id):
        self.settings = settings_for(school_id)
        self.groups = groups_for(school_id)
        self.bands = bands_for(school_id)
        self.default = next((g for g in self.groups if g.is_default), None)
        self.by_subject = {}
        for group in self.groups:
            for subject in group.subjects.all():
                self.by_subject.setdefault(subject.pk, group)

    def group_for(self, subject) -> ScoreGroup | None:
        return self.by_subject.get(getattr(subject, "pk", subject), self.default)

    def band_for(self, percent: Decimal) -> GradeBand | None:
        for band in self.bands:
            if percent >= band.minimum:
                return band
        return self.bands[-1] if self.bands else None

    def remark_for(self, percent: Decimal) -> str:
        band = self.band_for(percent)
        if band is None:
            return ""
        style = self.settings.remark_style
        if style == RemarkStyle.LETTERS:
            return band.letter or band.remark
        if style == RemarkStyle.BOTH and band.letter:
            return f"{band.letter} · {band.remark}"
        return band.remark


# ===========================================================================
# Who and what is on a class's cards
# ===========================================================================


def students_for(klass, term) -> list[Student]:
    """The children in ``klass`` for ``term``.

    The term's enrolments say who was in the class that term. For the current
    term, children placed in the class since are added, so a new arrival is not
    missing from the score sheet.
    """
    ids = set(
        StudentTermEnrolment.all_objects.filter(term=term, school_class=klass)
        .values_list("student_id", flat=True)
    )
    query = Student.all_objects.filter(pk__in=ids)
    if term.is_current:
        query = Student.all_objects.filter(school_id=klass.school_id).filter(
            Q(pk__in=ids) | Q(school_class=klass, status=StudentStatus.ACTIVE)
        )
    return list(query.select_related("school_class").order_by("last_name", "first_name"))


def subjects_for(klass) -> list[Subject]:
    return list(
        Subject.all_objects.filter(classes=klass, is_active=True).order_by("name")
    )


def ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _two_places(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _mark(value) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def show_number(value) -> str:
    """``15`` rather than ``15.0``; ``7.5`` stays ``7.5``."""
    if value is None:
        return ""
    value = Decimal(value)
    if value == value.to_integral_value():
        return str(int(value))
    return f"{value.normalize():f}"


# ===========================================================================
# The cards
# ===========================================================================


@dataclass
class SubjectLine:
    subject: Subject
    marks: list  # Decimal or None, one per column
    total: Decimal
    maximum: int
    entered: bool
    complete: bool
    remark: str = ""

    @property
    def percent(self) -> Decimal:
        return _two_places(self.total * HUNDRED / self.maximum) if self.maximum else ZERO

    @property
    def shown_marks(self) -> list[str]:
        return [show_number(m) if m is not None else "–" for m in self.marks]

    @property
    def shown_total(self) -> str:
        return show_number(self.total) if self.entered else "–"


@dataclass
class GroupTable:
    group: ScoreGroup
    lines: list[SubjectLine] = field(default_factory=list)

    @property
    def columns(self) -> list[dict]:
        return self.group.columns


@dataclass
class Card:
    student: Student
    tables: list[GroupTable]
    report: StudentReport | None
    obtained: Decimal = ZERO
    possible: int = 0
    position: int | None = None
    class_size: int = 0
    #: ``[(trait, rating), ...]`` in the school's order, ``""`` where not rated.
    traits: list = field(default_factory=list)
    skills: list = field(default_factory=list)
    #: On a third-term card, the whole session (:class:`YearSummary`).
    year: "YearSummary | None" = None

    @property
    def average(self) -> Decimal:
        return _two_places(self.obtained * HUNDRED / self.possible) if self.possible else ZERO

    @property
    def position_label(self) -> str:
        return ordinal(self.position) if self.position else "–"

    @property
    def has_marks(self) -> bool:
        return self.possible > 0

    @property
    def lines(self) -> list[SubjectLine]:
        return [line for table in self.tables for line in table.lines]


@dataclass
class ClassCards:
    klass: object
    term: object
    result: ClassResult | None
    marking: Marking
    subjects: list[Subject]
    cards: list[Card]

    def card_for(self, student_id) -> Card | None:
        return next((c for c in self.cards if c.student.pk == student_id), None)

    def subject_progress(self) -> list[dict]:
        """How far marking has got in each subject: children fully marked, of all."""
        rows = []
        size = len(self.cards)
        for subject in self.subjects:
            done = sum(
                1 for card in self.cards for line in card.lines
                if line.subject.pk == subject.pk and line.complete
            )
            rows.append({
                "subject": subject,
                "done": done,
                "size": size,
                "percent": int(done * 100 / size) if size else 0,
                "complete": size > 0 and done == size,
            })
        return rows

    @property
    def percent_entered(self) -> int:
        size = len(self.cards) * len(self.subjects)
        if not size:
            return 0
        done = sum(1 for card in self.cards for line in card.lines if line.complete)
        return int(done * 100 / size)


def class_cards(klass, term, *, students=None, year=True) -> ClassCards:
    """Every child's card for ``klass`` in ``term``."""
    marking = Marking(klass.school_id)
    students = students if students is not None else students_for(klass, term)
    subjects = subjects_for(klass)
    result = ClassResult.all_objects.filter(school_class=klass, term=term).first()
    ids = [s.pk for s in students]
    scores = {
        (row.student_id, row.subject_id): row
        for row in Score.all_objects.filter(term=term, student_id__in=ids)
    }
    reports = {
        row.student_id: row
        for row in StudentReport.all_objects.filter(term=term, student_id__in=ids)
    }

    cards = []
    for student in students:
        tables: dict[int, GroupTable] = {}
        obtained, possible = ZERO, 0
        for subject in subjects:
            group = marking.group_for(subject)
            if group is None:
                continue
            columns = group.columns or []
            saved = scores.get((student.pk, subject.pk))
            raw = list(saved.marks) if saved else []
            marks = [_mark(raw[i]) if i < len(raw) else None for i in range(len(columns))]
            entered = any(m is not None for m in marks)
            total = sum((m for m in marks if m is not None), ZERO)
            line = SubjectLine(
                subject=subject, marks=marks, total=total, maximum=group.maximum,
                entered=entered, complete=bool(columns) and all(m is not None for m in marks),
            )
            if entered:
                line.remark = marking.remark_for(line.percent)
                obtained += total
                possible += group.maximum
            tables.setdefault(group.pk, GroupTable(group=group)).lines.append(line)
        ordered = [tables[g.pk] for g in marking.groups if g.pk in tables]
        report = reports.get(student.pk)
        given = (report.ratings if report else None) or {}
        cards.append(Card(
            student=student, tables=ordered, report=report,
            obtained=obtained, possible=possible,
            traits=[(name, given.get(name, "")) for name in marking.settings.trait_list],
            skills=[(name, given.get(name, "")) for name in marking.settings.skill_list],
        ))

    ranked = sorted((c for c in cards if c.has_marks), key=lambda c: c.average, reverse=True)
    for index, card in enumerate(ranked):
        if index and card.average == ranked[index - 1].average:
            card.position = ranked[index - 1].position
        else:
            card.position = index + 1
    for card in cards:
        card.class_size = len(cards)
    sheet = ClassCards(
        klass=klass, term=term, result=result, marking=marking,
        subjects=subjects, cards=cards,
    )
    if year and term.sequence == TermSequence.THIRD and marking.settings.show_year_summary:
        attach_year(sheet)
    return sheet


# ===========================================================================
# The session: the third term card's year summary, and promotion
# ===========================================================================


def _mean(values) -> Decimal | None:
    values = [v for v in values if v is not None]
    return _two_places(sum(values, ZERO) / len(values)) if values else None


@dataclass
class YearSubject:
    subject: Subject
    #: The subject's mark as a percentage in each term of the session, or None.
    percents: list
    remark: str = ""

    @property
    def average(self) -> Decimal | None:
        return _mean(self.percents)

    @property
    def shown(self) -> list[str]:
        return [show_number(p) if p is not None else "–" for p in self.percents]


@dataclass
class YearSummary:
    terms: list
    subjects: list[YearSubject]
    #: The child's average in each term, or None where they had no marks.
    term_averages: list
    position: int | None = None
    class_size: int = 0
    remark: str = ""

    @property
    def average(self) -> Decimal | None:
        return _mean(self.term_averages)

    @property
    def position_label(self) -> str:
        return ordinal(self.position) if self.position else "–"

    @property
    def shown_term_averages(self) -> list[str]:
        return [show_number(a) if a is not None else "–" for a in self.term_averages]


def session_terms(term) -> list:
    """The terms of ``term``'s session at its campus, 1st to 3rd."""
    return list(
        Term.all_objects.filter(branch_id=term.branch_id, academic_year=term.academic_year)
        .order_by("sequence")
    )


def session_cards(klass, terms, students) -> list[ClassCards]:
    """``klass``'s cards in each of ``terms``, for the same children."""
    return [class_cards(klass, t, students=students, year=False) for t in terms]


def attach_year(sheet: ClassCards) -> None:
    """Give each third-term card the whole session: every subject in every term."""
    students = [c.student for c in sheet.cards]
    terms = session_terms(sheet.term)
    earlier = [t for t in terms if t.pk != sheet.term.pk and t.sequence < sheet.term.sequence]
    sheets = [*session_cards(sheet.klass, earlier, students), sheet]
    terms = [s.term for s in sheets]
    marking = sheet.marking
    for card in sheet.cards:
        per_term = [s.card_for(card.student.pk) for s in sheets]
        rows = []
        for subject in sheet.subjects:
            percents = []
            for term_card in per_term:
                line = next((l for l in term_card.lines if l.subject.pk == subject.pk), None) \
                    if term_card else None
                percents.append(line.percent if line and line.entered else None)
            row = YearSubject(subject=subject, percents=percents)
            if row.average is not None:
                row.remark = marking.remark_for(row.average)
                rows.append(row)
        card.year = YearSummary(
            terms=terms, subjects=rows,
            term_averages=[c.average if c and c.has_marks else None for c in per_term],
            class_size=len(sheet.cards),
        )
        if card.year.average is not None:
            card.year.remark = marking.remark_for(card.year.average)
    ranked = sorted((c for c in sheet.cards if c.year.average is not None),
                    key=lambda c: c.year.average, reverse=True)
    for index, card in enumerate(ranked):
        if index and card.year.average == ranked[index - 1].year.average:
            card.year.position = ranked[index - 1].year.position
        else:
            card.year.position = index + 1


def last_session_averages(klass, current_term, students) -> tuple[str, dict]:
    """Each child's average for the session before ``current_term``, in ``klass``.

    For Promote a class, which runs in a new session's 1st Term while the children
    are still in last session's class. Returns the session's name and
    ``{student pk: average}``, leaving out children with no marks that session.
    """
    if current_term is None:
        return "", {}
    before = (
        Term.all_objects.filter(branch_id=klass.branch_id, academic_year__lt=current_term.academic_year)
        .order_by("-academic_year").values_list("academic_year", flat=True).first()
    )
    if not before:
        return "", {}
    terms = list(Term.all_objects.filter(branch_id=klass.branch_id, academic_year=before)
                 .order_by("sequence"))
    sheets = session_cards(klass, terms, students)
    found = {}
    for student in students:
        average = _mean(
            c.average for c in (s.card_for(student.pk) for s in sheets) if c and c.has_marks
        )
        if average is not None:
            found[student.pk] = average
    return before, found


# ===========================================================================
# Holding a result for fees
# ===========================================================================


def owed_by_student(students) -> dict[int, Decimal]:
    """Everything each child still owes, confirmed money only.

    Money a parent has reported but the school has not checked does not count:
    the result opens when the payment is confirmed, as the parent is told.
    """
    from apps.students import fees

    students = list(students)
    if not students:
        return {}
    schedule = fees.load(students)
    return {s.pk: schedule.position_for(s).total_owed for s in students}


def is_held(owed: Decimal, settings: ResultSettings) -> bool:
    return bool(settings.hold_for_fees) and (owed or ZERO) > (settings.hold_allowance or ZERO)


# ===========================================================================
# The Results screen: every class at once
# ===========================================================================


@dataclass
class ClassProgress:
    klass: object
    term: object
    result: ClassResult | None
    students: int
    subjects: int
    complete: int

    @property
    def percent(self) -> int:
        size = self.students * self.subjects
        return int(self.complete * 100 / size) if size else 0

    @property
    def state(self) -> str:
        if self.result is not None and self.result.is_published:
            return "published"
        if not self.students or not self.subjects:
            return "empty"
        if self.percent >= 100:
            return "ready"
        return "started" if self.complete else "not_started"

    #: How each state is labelled and coloured on the Results screen. Paid green
    #: means done; amber means under way. Never red: nothing here is owed.
    STATES = {
        "published": ("Published", "status-paid", "paid"),
        "ready": ("Ready to publish", "status-paid", "paid"),
        "started": ("In progress", "status-partial", "partial"),
        "not_started": ("Not started", "status-unpaid", ""),
        "empty": ("No subjects or students", "status-unpaid", ""),
    }

    @property
    def label(self) -> str:
        return self.STATES[self.state][0]

    @property
    def pill(self) -> str:
        return self.STATES[self.state][1]

    @property
    def tone(self) -> str:
        return self.STATES[self.state][2]


def overview(pairs) -> list[ClassProgress]:
    """How far marking has got in each ``(class, term)``, in a fixed number of queries."""
    pairs = list(pairs)
    if not pairs:
        return []
    class_ids = {k.pk for k, _ in pairs}
    term_ids = {t.pk for _, t in pairs}
    markings = {school_id: Marking(school_id) for school_id in {k.school_id for k, _ in pairs}}

    subjects: dict[int, list[int]] = {}
    for class_id, subject_id in Subject.classes.through.objects.filter(
        class_id__in=class_ids, subject__is_active=True
    ).values_list("class_id", "subject_id"):
        subjects.setdefault(class_id, []).append(subject_id)

    members: dict[tuple, set] = {}
    for student_id, class_id, term_id in StudentTermEnrolment.all_objects.filter(
        term_id__in=term_ids, school_class_id__in=class_ids
    ).values_list("student_id", "school_class_id", "term_id"):
        members.setdefault((class_id, term_id), set()).add(student_id)
    current = {}
    for student_id, class_id in Student.all_objects.filter(
        school_class_id__in=class_ids, status=StudentStatus.ACTIVE
    ).values_list("pk", "school_class_id"):
        current.setdefault(class_id, set()).add(student_id)
    for klass, term in pairs:
        if term.is_current:
            members.setdefault((klass.pk, term.pk), set()).update(current.get(klass.pk, ()))

    all_students = set().union(*members.values()) if members else set()
    scores = {}
    for student_id, subject_id, term_id, marks in Score.all_objects.filter(
        term_id__in=term_ids, student_id__in=all_students
    ).values_list("student_id", "subject_id", "term_id", "marks"):
        scores[(student_id, subject_id, term_id)] = marks or []
    results = {
        (r.school_class_id, r.term_id): r
        for r in ClassResult.all_objects.filter(school_class_id__in=class_ids, term_id__in=term_ids)
    }

    rows = []
    for klass, term in pairs:
        marking = markings[klass.school_id]
        ids = members.get((klass.pk, term.pk), set())
        subject_ids = subjects.get(klass.pk, [])
        complete = 0
        for subject_id in subject_ids:
            group = marking.group_for(subject_id)
            width = len(group.columns) if group else 0
            for student_id in ids:
                marks = scores.get((student_id, subject_id, term.pk))
                if marks and width and len(marks) >= width and all(
                    m is not None and m != "" for m in marks[:width]
                ):
                    complete += 1
        rows.append(ClassProgress(
            klass=klass, term=term, result=results.get((klass.pk, term.pk)),
            students=len(ids), subjects=len(subject_ids), complete=complete,
        ))
    return rows


#: Comments to pick from on the report screen, by the remark the average earns.
#: A starting point the teacher edits, never sent as they are.
SUGGESTIONS = {
    "top": [
        "An excellent result. Keep it up.",
        "An enviable result. Keep it up.",
        "Outstanding work this term. Well done.",
    ],
    "good": [
        "A very good result. Keep working hard.",
        "Good work. There is room to do even better.",
        "A good term. Keep it up.",
    ],
    "middle": [
        "A fair result. More effort is needed.",
        "Can do better with more attention in class.",
        "Should give more time to studies at home.",
    ],
    "low": [
        "Needs to work much harder next term.",
        "Needs serious improvement. Please see the class teacher.",
        "More effort and support at home are needed.",
    ],
}


def suggestions_for(average: Decimal) -> list[str]:
    if average >= 80:
        key = "top"
    elif average >= 60:
        key = "good"
    elif average >= 45:
        key = "middle"
    else:
        key = "low"
    return SUGGESTIONS[key]
