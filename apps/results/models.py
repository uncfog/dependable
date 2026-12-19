"""Termly results: the scores teachers enter and the report card parents receive.

Every school issues the same kind of report card: score columns per subject, a
total, a remark, a position, ratings for behaviour and skills, comments, and when
next term begins. What changes from school to school is the detail -- how many
tests, what each is out of, what the remarks are called and which parts appear.
So the shape of the card lives in :class:`ResultSettings` and its two lists,
one per school, and nothing about it is hard-coded in a template.

    ResultSettings (one per school)
        ScoreGroup --  how a set of subjects is marked: "1st Test 20, 2nd Test 20, Exam 60"
        GradeBand  --  "80 and above is Excellent"

    ClassResult    --  one class, one term: draft or published
    Score          --  one child, one subject, one term: a mark per column
    StudentReport  --  one child, one term: attendance, ratings, comments

    TeachingAssignment -- a teacher's class (class teacher) or class and subject
    ScoreUpload        -- marks read from a spreadsheet or a photo, to check

Totals, averages, remarks and positions are worked out when the card is drawn
(:mod:`apps.results.cards`), never stored, so changing a grade band or a column
re-marks every card at once and no figure can drift from the marks it came from.
"""

from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from apps.core.models import BranchScopedModel, TenantScopedModel

#: What a new school starts with. Taken from the cards schools already hand out:
#: two tests and an exam, out of 100, and the six remarks most of them use.
DEFAULT_COLUMNS = [
    {"label": "1st Test", "max": 20},
    {"label": "2nd Test", "max": 20},
    {"label": "Exam", "max": 60},
]
DEFAULT_BANDS = [
    (80, "Excellent", "A"),
    (70, "Very good", "B"),
    (60, "Good", "C"),
    (50, "Average", "D"),
    (41, "Fair", "E"),
    (0, "Failed", "F"),
]
DEFAULT_TRAITS = (
    "Punctuality\nNeatness\nObedience\nAttentiveness\nParticipation in activities\n"
    "Honesty\nRelationship with others\nSelf control\nSense of responsibility\n"
    "Relationship with staff"
)
DEFAULT_SKILLS = "Creativity\nGames\nSports\nMusical skills"
#: The ratings a trait or skill can be given, best first.
RATINGS = ("A", "B", "C", "D", "E")


class RemarkStyle(models.TextChoices):
    WORDS = "words", "Words (Excellent, Very good…)"
    LETTERS = "letters", "Letters (A, B, C…)"
    BOTH = "both", "Both"


class ResultSettings(TenantScopedModel):
    """How one school's report cards look and are issued. One row per school."""

    remark_style = models.CharField(
        max_length=10, choices=RemarkStyle.choices, default=RemarkStyle.WORDS
    )
    show_position = models.BooleanField("position in class", default=True)
    show_marks_obtained = models.BooleanField("marks obtained and average", default=True)
    show_attendance = models.BooleanField("attendance", default=True)
    show_affective = models.BooleanField("affective report (behaviour)", default=True)
    affective_traits = models.TextField(
        "behaviour rated", default=DEFAULT_TRAITS, blank=True,
        help_text="One per line.",
    )
    show_psychomotor = models.BooleanField("psychomotor report (skills)", default=True)
    psychomotor_skills = models.TextField(
        "skills rated", default=DEFAULT_SKILLS, blank=True, help_text="One per line.",
    )
    show_class_teacher_comment = models.BooleanField("class teacher's comment", default=True)
    show_head_comment = models.BooleanField("head's comment", default=True)
    head_title = models.CharField(
        "head's title", max_length=40, default="Head Teacher",
        help_text='As printed: "Head Teacher", "Principal", "Proprietress".',
    )
    show_counsellor_remark = models.BooleanField("guidance counsellor's remark", default=False)
    show_fees = models.BooleanField(
        "fees owing", default=True,
        help_text="What the child still owes, from SchoolCord's fee records.",
    )
    show_next_term = models.BooleanField("next term begins", default=True)
    hold_for_fees = models.BooleanField(
        "hold results until fees are paid", default=True,
        help_text="Parents see that the result is ready, and it opens once the "
        "balance is paid and confirmed.",
    )
    hold_allowance = models.DecimalField(
        "still open if owing up to", max_digits=12, decimal_places=2, default=Decimal("0"),
        help_text="₦0 means fully paid. A child owing this much or less still gets the result.",
    )
    show_year_summary = models.BooleanField(
        "year summary on the third term card", default=True,
        help_text="Each subject's mark in all three terms, the year's average and "
        "the position for the year.",
    )
    promotion_mark = models.DecimalField(
        "average needed to move up", max_digits=5, decimal_places=2, null=True, blank=True,
        help_text="The year's average a child needs. Promote a class leaves anyone "
        "below it unticked, for you to check. Leave blank to tick everyone.",
    )

    class Meta(TenantScopedModel.Meta):
        abstract = False
        verbose_name = "result settings"
        verbose_name_plural = "result settings"
        constraints = [
            models.UniqueConstraint(fields=["school"], name="one_result_settings_per_school")
        ]

    def __str__(self) -> str:
        return f"Result settings for {self.school_id}"

    @staticmethod
    def _lines(text: str) -> list[str]:
        return [line.strip() for line in (text or "").splitlines() if line.strip()]

    @property
    def trait_list(self) -> list[str]:
        return self._lines(self.affective_traits) if self.show_affective else []

    @property
    def skill_list(self) -> list[str]:
        return self._lines(self.psychomotor_skills) if self.show_psychomotor else []


class ScoreGroup(TenantScopedModel):
    """A way of marking: its columns, and the subjects marked that way.

    A school with one way of marking has one group. The card in the photo had two:
    main subjects out of 100 and early-years skills out of 50. A subject no group
    names is marked the default group's way.
    """

    name = models.CharField(max_length=60, default="Main subjects")
    #: ``[{"label": "1st Test", "max": 20}, ...]`` in the order printed.
    columns = models.JSONField(default=list)
    subjects = models.ManyToManyField(
        "academics.Subject", related_name="score_groups", blank=True
    )
    is_default = models.BooleanField(default=False)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta(TenantScopedModel.Meta):
        abstract = False
        ordering = ["order", "pk"]

    def __str__(self) -> str:
        return self.name

    @property
    def maximum(self) -> int:
        return sum(int(column.get("max") or 0) for column in self.columns or [])

    def clean(self):
        super().clean()
        if not self.columns:
            raise ValidationError({"columns": "Add at least one column."})
        for column in self.columns:
            if not str(column.get("label", "")).strip() or int(column.get("max") or 0) <= 0:
                raise ValidationError({"columns": "Each column needs a name and a mark above 0."})


class GradeBand(TenantScopedModel):
    """From ``minimum`` per cent upward, until the next band, a subject earns ``remark``."""

    minimum = models.PositiveSmallIntegerField(help_text="Lowest percentage in this band.")
    remark = models.CharField(max_length=40)
    letter = models.CharField(max_length=4, blank=True)

    class Meta(TenantScopedModel.Meta):
        abstract = False
        ordering = ["-minimum"]

    def __str__(self) -> str:
        return f"{self.minimum}+ {self.remark}"


class ResultStatus(models.TextChoices):
    DRAFT = "draft", "Not published"
    PUBLISHED = "published", "Published"


class ClassResult(BranchScopedModel):
    """One class's results for one term, and whether parents can see them."""

    branch = models.ForeignKey(
        "schools.Branch", on_delete=models.CASCADE, related_name="class_results"
    )
    school_class = models.ForeignKey(
        "academics.Class", on_delete=models.CASCADE, related_name="results"
    )
    term = models.ForeignKey("fees.Term", on_delete=models.CASCADE, related_name="class_results")
    status = models.CharField(
        max_length=12, choices=ResultStatus.choices, default=ResultStatus.DRAFT
    )
    days_opened = models.PositiveSmallIntegerField(
        "days school opened", null=True, blank=True
    )
    next_term_begins = models.DateField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta(BranchScopedModel.Meta):
        abstract = False
        constraints = [
            models.UniqueConstraint(
                fields=["school_class", "term"], name="one_result_per_class_per_term"
            )
        ]

    def __str__(self) -> str:
        return f"{self.school_class} {self.term}"

    @property
    def is_published(self) -> bool:
        return self.status == ResultStatus.PUBLISHED


class Score(BranchScopedModel):
    """One child's marks in one subject for one term, a number per column."""

    branch = models.ForeignKey(
        "schools.Branch", on_delete=models.CASCADE, related_name="result_scores"
    )
    student = models.ForeignKey(
        "students.Student", on_delete=models.CASCADE, related_name="result_scores"
    )
    term = models.ForeignKey("fees.Term", on_delete=models.CASCADE, related_name="result_scores")
    subject = models.ForeignKey(
        "academics.Subject", on_delete=models.CASCADE, related_name="result_scores"
    )
    #: One entry per column of the subject's group, ``None`` where nothing is entered.
    marks = models.JSONField(default=list)
    entered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta(BranchScopedModel.Meta):
        abstract = False
        constraints = [
            models.UniqueConstraint(
                fields=["student", "term", "subject"], name="one_score_per_subject_per_term"
            )
        ]
        indexes = [models.Index(fields=["term", "subject"])]

    def __str__(self) -> str:
        return f"{self.student_id} {self.subject_id} {self.marks}"


class StudentReport(BranchScopedModel):
    """Everything on a child's card that is not a mark."""

    branch = models.ForeignKey(
        "schools.Branch", on_delete=models.CASCADE, related_name="student_reports"
    )
    student = models.ForeignKey(
        "students.Student", on_delete=models.CASCADE, related_name="result_reports"
    )
    term = models.ForeignKey("fees.Term", on_delete=models.CASCADE, related_name="student_reports")
    days_present = models.PositiveSmallIntegerField(null=True, blank=True)
    #: ``{"Punctuality": "A", ...}`` for both the behaviour traits and the skills.
    ratings = models.JSONField(default=dict, blank=True)
    class_teacher_comment = models.TextField(blank=True)
    head_comment = models.TextField(blank=True)
    counsellor_remark = models.TextField(blank=True)

    class Meta(BranchScopedModel.Meta):
        abstract = False
        constraints = [
            models.UniqueConstraint(
                fields=["student", "term"], name="one_report_per_student_per_term"
            )
        ]

    def __str__(self) -> str:
        return f"Report for {self.student_id} in {self.term_id}"


class TeachingAssignment(BranchScopedModel):
    """What a teacher account may mark.

    With no subject, the teacher is the class teacher: every subject of the class,
    and each child's ratings, attendance and the class teacher's comment. With a
    subject, only that subject's marks in that class.
    """

    branch = models.ForeignKey(
        "schools.Branch", on_delete=models.CASCADE, related_name="teaching_assignments"
    )
    teacher = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="teaching_assignments"
    )
    school_class = models.ForeignKey(
        "academics.Class", on_delete=models.CASCADE, related_name="teaching_assignments"
    )
    subject = models.ForeignKey(
        "academics.Subject", on_delete=models.CASCADE, null=True, blank=True,
        related_name="teaching_assignments",
    )

    class Meta(BranchScopedModel.Meta):
        abstract = False
        constraints = [
            models.UniqueConstraint(
                fields=["teacher", "school_class", "subject"], name="one_assignment_per_subject",
            ),
            models.UniqueConstraint(
                fields=["teacher", "school_class"], condition=models.Q(subject__isnull=True),
                name="one_class_teacher_assignment",
            ),
        ]

    @property
    def is_class_teacher(self) -> bool:
        return self.subject_id is None


class UploadStatus(models.TextChoices):
    READING = "reading", "Reading"
    READY = "ready", "Ready to check"
    FAILED = "failed", "Could not be read"
    SAVED = "saved", "Saved"


class UploadKind(models.TextChoices):
    SPREADSHEET = "spreadsheet", "Spreadsheet"
    PHOTO = "photo", "Photo"


class ScoreUpload(BranchScopedModel):
    """One subject's marks for one class, from a spreadsheet or a photo of a score sheet.

    Nothing is saved from here: ``rows`` prefill the score sheet, and the teacher
    checks every mark and saves it there, like marks typed by hand.
    """

    branch = models.ForeignKey(
        "schools.Branch", on_delete=models.CASCADE, related_name="score_uploads"
    )
    school_class = models.ForeignKey(
        "academics.Class", on_delete=models.CASCADE, related_name="score_uploads"
    )
    term = models.ForeignKey("fees.Term", on_delete=models.CASCADE, related_name="score_uploads")
    subject = models.ForeignKey(
        "academics.Subject", on_delete=models.CASCADE, related_name="score_uploads"
    )
    kind = models.CharField(max_length=12, choices=UploadKind.choices)
    status = models.CharField(max_length=10, choices=UploadStatus.choices, default=UploadStatus.READING)
    file = models.FileField(upload_to="score-uploads/%Y/%m/", blank=True)
    content_type = models.CharField(max_length=80, blank=True)
    #: ``[{"student": pk or None, "name": "as written", "marks": ["12", null, ...],
    #: "unsure": bool}]``, one per row read.
    rows = models.JSONField(default=list, blank=True)
    note = models.CharField(max_length=300, blank=True)
    busy_until = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+",
    )

    class Meta(BranchScopedModel.Meta):
        abstract = False
        ordering = ["-created_at"]

    def matched(self) -> dict[int, list]:
        return {row["student"]: row["marks"] for row in self.rows if row.get("student")}

    def unmatched(self) -> list[dict]:
        return [row for row in self.rows if not row.get("student")]
