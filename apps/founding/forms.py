from __future__ import annotations

from django import forms

from apps.core.forms import StyledFormMixin

from . import config
from .models import FoundingApplication

YES_NO = (("", "Choose one"), ("yes", "Yes"), ("no", "No"))


def _yes_no(label: str) -> forms.TypedChoiceField:
    return forms.TypedChoiceField(
        label=label, choices=YES_NO, coerce=lambda v: v == "yes", empty_value=None,
    )


class FoundingApplicationForm(StyledFormMixin, forms.ModelForm):
    #: A field no person sees. A bot that fills every box fills this one too.
    website = forms.CharField(required=False)

    students = forms.IntegerField(
        label="Number of students", min_value=config.MIN_STUDENTS, max_value=config.MAX_STUDENTS,
        widget=forms.NumberInput(attrs={"inputmode": "numeric", "placeholder": "e.g. 350"}),
    )
    average_fee = forms.IntegerField(
        label="Average fee per student, per term (₦)",
        min_value=config.MIN_AVERAGE_FEE, max_value=config.MAX_AVERAGE_FEE,
        widget=forms.NumberInput(attrs={"inputmode": "numeric", "placeholder": "e.g. 85000"}),
    )
    parents_owed = forms.IntegerField(
        label="How many parents still owed at the end of last term?", min_value=0,
        widget=forms.NumberInput(attrs={"inputmode": "numeric", "placeholder": "e.g. 40"}),
    )
    can_do_setup_call = _yes_no("Can you do a 30-minute setup call?")
    has_alert_email_access = _yes_no("Do you have access to the email your bank sends credit alerts to?")
    start_term = forms.ChoiceField(
        label="When would you like to start?", choices=(("", "Choose a term"), *config.START_TERMS),
    )
    slot_fee_agreed = forms.BooleanField(
        required=True,
        label=(
            "I understand the slot fee reserves our place. It is not an extra charge: "
            "it comes off our first term, and it is returned in full if you can't onboard us."
        ),
        error_messages={"required": "Please tick this to reserve a place."},
    )

    class Meta:
        model = FoundingApplication
        fields = [
            "school_name", "area", "contact_name", "role", "whatsapp", "email",
            "students", "average_fee", "parents_pay", "recorded_how", "parents_owed",
            "fees_handled_by", "can_do_setup_call", "has_alert_email_access", "start_term",
            "paying_account_name", "slot_fee_agreed",
        ]
        labels = {
            "area": "State and area",
            "whatsapp": "WhatsApp number",
            "email": "Email address",
            "parents_pay": "How do parents pay now?",
            "recorded_how": "How are payments recorded now?",
            "fees_handled_by": "Who handles fees?",
            "paying_account_name": "Name on the bank account you'll pay from",
        }
        help_texts = {
            "paying_account_name": "Exactly as your bank shows it. We use it to spot your slot fee when it arrives.",
        }
        widgets = {
            "whatsapp": forms.TextInput(attrs={"type": "tel", "inputmode": "tel", "autocomplete": "tel", "placeholder": "080 0000 0000"}),
            "email": forms.EmailInput(attrs={"autocomplete": "email"}),
            "contact_name": forms.TextInput(attrs={"autocomplete": "name"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("role", "parents_pay", "recorded_how", "fees_handled_by"):
            field = self.fields[name]
            field.choices = [("", "Choose one"), *[c for c in field.choices if c[0]]]
        self.fields["website"].widget.attrs.update({"tabindex": "-1", "autocomplete": "off"})
        self.fields["slot_fee_agreed"].widget.attrs["class"] = ""

    def is_bot(self) -> bool:
        return bool((self.data.get("website") or "").strip())

    def clean_whatsapp(self):
        phone = self.cleaned_data["whatsapp"].strip()
        digits = "".join(c for c in phone if c.isdigit())
        if not 10 <= len(digits) <= 15:
            raise forms.ValidationError("Enter a WhatsApp number we can reach, like 080 0000 0000.")
        return phone

    def clean_start_term(self):
        return dict(config.START_TERMS)[self.cleaned_data["start_term"]]

    def clean(self):
        data = super().clean()
        students, owed = data.get("students"), data.get("parents_owed")
        if students is not None and owed is not None and owed > students:
            self.add_error("parents_owed", "This can't be more than the number of students.")
        for name in ("school_name", "area", "contact_name", "paying_account_name"):
            if name in data and not (data[name] or "").strip():
                self.add_error(name, "This field is required.")
        return data
