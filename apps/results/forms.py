"""Forms for the results screens.

The settings form is an ordinary ModelForm. The score columns, the grade bands and
the ratings are rows a school adds and removes, so they are read from the POST by
:func:`parse_columns`, :func:`parse_bands` and the views, with the same messages a
form would give.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from django import forms
from django.core.exceptions import ValidationError

from apps.core.forms import StyledFormMixin

from .models import ClassResult, ResultSettings

MAX_COLUMNS = 8
MAX_BANDS = 12


class ResultSettingsForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = ResultSettings
        fields = [
            "remark_style",
            "show_position",
            "show_marks_obtained",
            "show_attendance",
            "show_affective",
            "affective_traits",
            "show_psychomotor",
            "psychomotor_skills",
            "show_class_teacher_comment",
            "show_head_comment",
            "head_title",
            "show_counsellor_remark",
            "show_fees",
            "show_next_term",
            "hold_for_fees",
            "hold_allowance",
            "show_year_summary",
            "promotion_mark",
        ]
        widgets = {
            "affective_traits": forms.Textarea(attrs={"rows": 5}),
            "psychomotor_skills": forms.Textarea(attrs={"rows": 4}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        allowance = self.initial.get("hold_allowance")
        if allowance is not None and allowance == int(allowance):
            self.initial["hold_allowance"] = int(allowance)

    def clean_promotion_mark(self):
        value = self.cleaned_data.get("promotion_mark")
        if value is not None and not (0 <= value <= 100):
            raise ValidationError("Enter a percentage from 0 to 100, or leave it blank.")
        return value

    def clean_hold_allowance(self):
        value = self.cleaned_data.get("hold_allowance") or Decimal("0")
        if value < 0:
            raise ValidationError("Enter ₦0 or more.")
        return value


class ClassResultForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = ClassResult
        fields = ["days_opened", "next_term_begins"]
        widgets = {"next_term_begins": forms.DateInput(attrs={"type": "date"})}


def parse_columns(text: str) -> list[dict]:
    """``"1st Test 20, 2nd Test 20, Exam 60"`` as columns, or a ValidationError.

    Each column is a name and the mark it is out of, separated by commas or new
    lines. "Exam: 60", "Exam 60" and "Exam (60)" all read the same.
    """
    parts = [p.strip() for p in re.split(r"[,\n;]+", text or "") if p.strip()]
    if not parts:
        raise ValidationError("Add at least one column, like “Exam 60”.")
    if len(parts) > MAX_COLUMNS:
        raise ValidationError(f"Use {MAX_COLUMNS} columns or fewer.")
    columns = []
    for part in parts:
        found = re.match(r"^(.*?)[\s:(]*(\d{1,3})\)?\s*$", part)
        if not found or not found.group(1).strip():
            raise ValidationError(f"“{part}” needs a name and a mark, like “Exam 60”.")
        label, top = found.group(1).strip(" :-"), int(found.group(2))
        if top <= 0:
            raise ValidationError(f"“{label}” must be out of more than 0.")
        columns.append({"label": label[:30], "max": top})
    return columns


def columns_text(columns) -> str:
    return ", ".join(f"{c['label']} {c['max']}" for c in columns or [])


def parse_bands(minimums, remarks, letters) -> list[tuple[int, str, str]]:
    """The grade bands typed on the settings page, highest first."""
    bands = []
    for minimum, remark, letter in zip(minimums, remarks, letters):
        minimum, remark, letter = minimum.strip(), remark.strip(), letter.strip()
        if not (minimum or remark or letter):
            continue
        if not remark:
            raise ValidationError("Every grade band needs a remark, like “Excellent”.")
        try:
            value = int(minimum)
        except ValueError:
            raise ValidationError(f"“{remark}” needs the lowest score for it, 0 to 100.")
        if not 0 <= value <= 100:
            raise ValidationError(f"“{remark}” must start between 0 and 100.")
        bands.append((value, remark[:40], letter[:4]))
    if not bands:
        raise ValidationError("Add at least one grade band.")
    if len(bands) > MAX_BANDS:
        raise ValidationError(f"Use {MAX_BANDS} grade bands or fewer.")
    starts = [b[0] for b in bands]
    if len(set(starts)) != len(starts):
        raise ValidationError("Two grade bands start at the same score.")
    bands.sort(key=lambda b: b[0], reverse=True)
    if bands[-1][0] != 0:
        raise ValidationError("The lowest band must start at 0, so every score gets a remark.")
    return bands


def parse_mark(value: str, top: int):
    """A typed mark: ``None`` if blank, a Decimal from 0 to ``top``, or an error."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        mark = Decimal(value)
    except InvalidOperation:
        raise ValidationError(f"“{value}” is not a number.")
    if mark < 0 or mark > top:
        raise ValidationError(f"{value} is more than {top}." if mark > top else "Marks can't be below 0.")
    if (mark * 2) % 1 != 0:
        raise ValidationError("Use whole or half marks.")
    return mark
