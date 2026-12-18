from __future__ import annotations

import re

from django import forms

from apps.core.forms import StyledFormMixin
from apps.core.ng_places import StateCityMixin

from . import config
from .models import PioneerApplication


class PioneerApplicationForm(StyledFormMixin, forms.ModelForm, StateCityMixin):
    """The public application. No account, no password, no reference code."""

    #: A field no person sees. A bot that fills every box fills this one too.
    website = forms.CharField(required=False)

    number_of_students = forms.IntegerField(
        label="Number of students", min_value=config.MIN_STUDENTS, max_value=config.MAX_STUDENTS,
        widget=forms.NumberInput(attrs={"inputmode": "numeric", "placeholder": "e.g. 350"}),
    )
    average_fee_per_student = forms.IntegerField(
        label="Average fee per student, per term (₦)",
        min_value=config.MIN_AVERAGE_FEE, max_value=config.MAX_AVERAGE_FEE,
        widget=forms.NumberInput(attrs={"inputmode": "numeric", "placeholder": "e.g. 85000"}),
    )
    terms_per_year = forms.IntegerField(
        label="Terms per year", min_value=config.MIN_TERMS, max_value=config.MAX_TERMS, initial=3,
        widget=forms.NumberInput(attrs={"inputmode": "numeric"}),
    )

    class Meta:
        model = PioneerApplication
        fields = [
            "school_name", "contact_name", "phone", "email", "state", "city",
            "number_of_students", "average_fee_per_student", "terms_per_year",
            "how_they_collect_fees", "biggest_problem", "paying_account_name",
        ]
        labels = {
            "phone": "Phone number (WhatsApp if you have it)",
            "email": "Email address (optional)",
            "how_they_collect_fees": "How do you collect fees now?",
            "biggest_problem": "Your biggest problem with fees (optional)",
            "paying_account_name": "Name on the bank account you'll pay from (optional)",
        }
        help_texts = {
            "email": "We'll send a copy of your quote here.",
            "paying_account_name": "Exactly as your bank shows it. It helps us spot your slot fee when it arrives.",
        }
        widgets = {
            "phone": forms.TextInput(attrs={"type": "tel", "inputmode": "tel", "autocomplete": "tel", "placeholder": "080 0000 0000"}),
            "email": forms.EmailInput(attrs={"autocomplete": "email"}),
            "contact_name": forms.TextInput(attrs={"autocomplete": "name"}),
            "biggest_problem": forms.Textarea(attrs={"rows": 3, "maxlength": 1000}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setup_state_city()
        field = self.fields["how_they_collect_fees"]
        field.choices = [("", "Choose one"), *[c for c in field.choices if c[0]]]
        self.fields["website"].widget.attrs.update({"tabindex": "-1", "autocomplete": "off"})

    def is_bot(self) -> bool:
        return bool((self.data.get("website") or "").strip())

    def clean_phone(self):
        phone = " ".join(self.cleaned_data["phone"].split())
        if re.search(r"[^\d\s+()\-]", phone):
            raise forms.ValidationError("Use digits only, like 080 0000 0000.")
        digits = "".join(c for c in phone if c.isdigit())
        if not 10 <= len(digits) <= 15:
            raise forms.ValidationError("Enter a phone number we can reach, like 080 0000 0000.")
        return phone

    def clean_biggest_problem(self):
        return (self.cleaned_data.get("biggest_problem") or "").strip()[:1000]

    def clean(self):
        data = self.clean_state_city(super().clean())
        for name in ("school_name", "contact_name"):
            if name in data:
                data[name] = " ".join((data[name] or "").split())
                if not data[name]:
                    self.add_error(name, "This field is required.")
        return data
