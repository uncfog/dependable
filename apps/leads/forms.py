from __future__ import annotations

from django import forms
from django.core.validators import validate_email

from .models import ChatEnquiry, HeardAbout, PollResponse, ReachBy, SchoolLead

#: A field no person sees or fills. A bot that fills every box fills this one, and
#: its answer is thanked and thrown away.
HONEYPOT = "website"


class _Honeypot(forms.Form):
    website = forms.CharField(required=False)

    def is_bot(self) -> bool:
        return bool((self.data.get(HONEYPOT) or "").strip())


class ChatForm(_Honeypot, forms.ModelForm):
    class Meta:
        model = ChatEnquiry
        fields = ["who", "school", "need", "question", "reach_by", "contact"]

    def clean_contact(self):
        contact = self.cleaned_data["contact"].strip()
        reach_by = self.cleaned_data.get("reach_by")
        if reach_by == ReachBy.EMAIL:
            try:
                validate_email(contact)
            except forms.ValidationError:
                raise forms.ValidationError("Enter an email address we can write to.")
        elif reach_by in (ReachBy.WHATSAPP, ReachBy.PHONE):
            digits = "".join(c for c in contact if c.isdigit())
            if not 7 <= len(digits) <= 15:
                raise forms.ValidationError("Enter a phone number we can reach.")
        return contact


class PollForm(_Honeypot, forms.ModelForm):
    class Meta:
        model = PollResponse
        fields = ["who", "reason", "comment"]


class HeardForm(_Honeypot, forms.ModelForm):
    class Meta:
        model = HeardAbout
        fields = ["source"]


class AddSchoolForm(_Honeypot, forms.ModelForm):
    """Add your school: school name, your name, phone, and where you heard."""

    class Meta:
        model = SchoolLead
        fields = ["school_name", "contact_name", "phone", "heard_from"]

    def clean(self):
        data = super().clean()
        for name in ("school_name", "contact_name", "phone"):
            if not (data.get(name) or "").strip():
                raise forms.ValidationError("Please fill in every field.")
        return data

    def clean_phone(self):
        phone = self.cleaned_data["phone"].strip()
        digits = "".join(c for c in phone if c.isdigit())
        if phone and not 10 <= len(digits) <= 15:
            raise forms.ValidationError("Enter a phone number we can call, like 080 0000 0000.")
        return phone
