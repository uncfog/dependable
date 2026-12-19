"""The forms behind Account settings: a person's own name, email and password."""

from __future__ import annotations

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.base_user import BaseUserManager
from django.contrib.auth.forms import PasswordChangeForm
from django.core.exceptions import ValidationError

from apps.core.forms import StyledFormMixin
from apps.core.roles import Role
from apps.schools.models import Branch

from .invites import set_random_password, unique_username


class ProfileForm(StyledFormMixin, forms.ModelForm):
    """How a person is named on screen, and what they do at the school.

    Both were previously only editable in the Django admin, which a proprietor
    cannot reach -- so a school whose owner was invited as "Owner" with no
    surname had no way to correct it, and the sidebar, the staff list and every
    "prepared for" line on a report carried the wrong name indefinitely.

    Deliberately *not* on this form: the role, the school and the campus. Those
    decide what the account can see, so they are somebody else's to set -- see
    ``StaffAccountForm``, which is the screen that does. A form where you could
    promote yourself would not be a profile form.

    ``job_title`` is free text and stays that way: it is the job the person
    does, which is a school's own vocabulary, and it is never read to decide
    access. The permission role answers that, and the two are kept apart on
    purpose -- see apps/core/roles.py.
    """

    class Meta:
        model = get_user_model()
        fields = ["first_name", "last_name", "job_title"]
        widgets = {
            "first_name": forms.TextInput(
                attrs={"autocomplete": "given-name", "placeholder": "Ada"}
            ),
            "last_name": forms.TextInput(
                attrs={"autocomplete": "family-name", "placeholder": "Okonkwo"}
            ),
            "job_title": forms.TextInput(
                attrs={
                    "autocomplete": "organization-title",
                    "placeholder": "Head of Mathematics",
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["first_name"].label = "First name"
        self.fields["last_name"].label = "Surname"
        self.fields["job_title"].label = "Job title"
        self.fields["job_title"].help_text = ""
        # A blank display name leaves the shell falling back to the username,
        # which is derived from an email address and reads like one.
        self.fields["first_name"].required = True
        self.fields["last_name"].required = True

    def _tidy(self, name: str) -> str:
        return " ".join(self.cleaned_data.get(name, "").split())

    def clean_first_name(self):
        return self._tidy("first_name")

    def clean_last_name(self):
        return self._tidy("last_name")

    def clean_job_title(self):
        return self._tidy("job_title")


class EmailChangeForm(StyledFormMixin, forms.Form):
    """Change the address an account signs in with and recovers to.

    Asks for the current password: whoever holds an unattended session should
    not be able to point the account's password-reset emails at themselves.
    """

    email = forms.EmailField(
        label="New email address",

        widget=forms.EmailInput(attrs={"autocomplete": "email"}),
    )
    current_password = forms.CharField(
        label="Current password",

        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )

    def __init__(self, user, *args, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_email(self):
        from apps.core.contact_checks import check_email

        email = BaseUserManager.normalize_email(check_email(self.cleaned_data["email"]))
        if email.lower() == (self.user.email or "").lower():
            raise ValidationError("That is already your email address.")
        others = get_user_model().objects.filter(email__iexact=email).exclude(pk=self.user.pk)
        if others.exists():
            raise ValidationError("Another account already uses that email address.")
        return email

    def clean_current_password(self):
        password = self.cleaned_data["current_password"]
        if not self.user.check_password(password):
            raise ValidationError("That is not your current password.")
        return password

    def save(self):
        self.user.email = self.cleaned_data["email"]
        self.user.save(update_fields=["email"])
        return self.user


class AccountPasswordForm(StyledFormMixin, PasswordChangeForm):
    """Django's password change on the design system.

    The old password, then the new one twice, checked against
    AUTH_PASSWORD_VALIDATORS -- the same policy signup and the reset flow apply.
    The rules show only when one is broken, as the error (the owner's review,
    19 Dec): no list of them under the field.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.help_text = ""

class StaffAccountForm(StyledFormMixin, forms.Form):
    """Create a login for somebody who works at this school.

    Two fields do different jobs and are deliberately not one: **permission
    role** is what the account may see, **job title** is what the person does.
    Promoting a bursar to "Head of Finance" is an HR change, not an access
    change, which is why the platform refuses to infer either from the other.

    No password field. The account is given a long random password nobody --
    including the proprietor creating it -- ever sees, and the person sets
    their own from an emailed link. A proprietor who typed a colleague's
    password would know it, and the colleague could never be sure they didn't.
    """

    #: Roles a school may hand out, and the two that are absent are absent for
    #: different reasons.
    #:
    #: ``PLATFORM_OWNER`` is not a school's to give at all: platform staff are
    #: made with the ``create_platform_owner`` command, by somebody with a shell.
    #:
    #: ``SCHOOL_OWNER`` is not offered either, and that is the newer rule. There
    #: is one proprietor per school for now, and an owner who could invite a
    #: second one would be handing over the only role that can invite -- and the
    #: only one that can switch an account off -- with no way to take it back
    #: from this screen. Until there is a reason to have two, the answer to "can
    #: I add another owner?" is "ask the platform", which is a conversation
    #: rather than a dropdown.
    #:
    #: Both are refused in ``clean_role`` as well, not just left out of the
    #: choices, because a ``<select>`` is a suggestion and a POST is not.
    ASSIGNABLE_ROLES = (Role.PRINCIPAL, Role.BURSAR, Role.TEACHER)

    full_name = forms.CharField(
        label="Full name", max_length=150,
        widget=forms.TextInput(attrs={"autocomplete": "name"}),
    )
    email = forms.EmailField(
        label="Email address",
        help_text="They sign in with it, and the link to set their password "
                  "goes here.",
        widget=forms.EmailInput(attrs={"autocomplete": "email"}),
    )
    role = forms.ChoiceField(
        label="Permission role",
        help_text="What the account may see and change.",
    )
    branch = forms.ModelChoiceField(
        queryset=Branch.objects.none(),
        required=False,
        label="Campus",
        help_text="Principals, bursars and teachers work at one campus. Leave blank for "
                  "an account that covers the whole school.",
    )
    job_title = forms.CharField(
        label="Job title", max_length=120, required=False,
        help_text="What they do, e.g. 'Head of Mathematics'. No effect on access.",
    )
    phone = forms.CharField(label="Phone", max_length=32, required=False)

    def __init__(self, *args, creator=None, **kwargs):
        self.creator = creator
        self.school = getattr(creator, "school", None)
        super().__init__(*args, **kwargs)
        self.fields["role"].choices = [
            (role.value, role.label)
            for role in Role
            if role in self.ASSIGNABLE_ROLES
        ]
        # Scoped manager: the campuses offered are this school's own, so the
        # dropdown cannot name -- or be edited to name -- another school's.
        self.fields["branch"].queryset = Branch.objects.filter(is_active=True)

    def clean_email(self):
        from apps.core.contact_checks import check_email

        email = BaseUserManager.normalize_email(check_email(self.cleaned_data["email"]))
        if get_user_model().objects.filter(email__iexact=email).exists():
            raise ValidationError(
                "An account with that email address already exists. If they "
                "have forgotten their password, they can reset it from the "
                "sign-in page."
            )
        return email

    def clean_phone(self):
        from apps.core.contact_checks import check_phone

        value = self.cleaned_data.get("phone", "").strip()
        return check_phone(value) if value else ""

    def clean_role(self):
        role = self.cleaned_data["role"]
        if role not in {r.value for r in self.ASSIGNABLE_ROLES}:
            # Unreachable from the form, reachable by hand.
            raise ValidationError("That is not a role this school can assign.")
        return role

    def clean(self):
        cleaned = super().clean()
        if self.school is None:
            raise ValidationError(
                "This account is not attached to a school, so it cannot create "
                "staff for one."
            )
        role, branch = cleaned.get("role"), cleaned.get("branch")
        if role in {Role.PRINCIPAL, Role.BURSAR, Role.TEACHER} and branch is None:
            self.add_error(
                "branch",
                f"A {Role(role).label.lower()} works at one campus. Choose which.",
            )
        if role == Role.SCHOOL_OWNER and branch is not None:
            # Not an error worth refusing over: an owner sees every campus
            # whatever is stored, so the tidier answer is to store nothing.
            cleaned["branch"] = None
        if branch is not None and branch.school_id != self.school.pk:
            raise ValidationError("That campus belongs to a different school.")
        return cleaned

    def save(self):
        """Create the account with a password nobody knows. Unsaved until now."""
        first, _, last = " ".join(self.cleaned_data["full_name"].split()).partition(" ")
        user = get_user_model()(
            username=unique_username(self.cleaned_data["email"]),
            email=self.cleaned_data["email"],
            first_name=first[:150],
            last_name=last[:150],
            role=self.cleaned_data["role"],
            # Never from the form: the school is whoever is signed in, so a
            # posted school_id cannot file an account under another tenant.
            school=self.school,
            branch=self.cleaned_data.get("branch"),
            job_title=self.cleaned_data.get("job_title", ""),
            phone=self.cleaned_data.get("phone", ""),
        )
        set_random_password(user)
        user.full_clean(exclude=["password"])
        user.save()
        return user


# ---------------------------------------------------------------------------
# Bulk invitations
#
# A school opening for the term issues several logins at once -- a principal, a
# bursar, maybe a second bursar for the other campus -- and doing that one form
# at a time means finding the New button again between each.
#
# The row form below is StaffAccountForm with the optional fields dropped, so
# the same validation and the same "nobody ever knows the password" creation
# path is used. Nothing about an account created here differs from one created
# singly; only the number of page loads does.
# ---------------------------------------------------------------------------


class StaffRowForm(StaffAccountForm):
    """One row of the bulk invitation table.

    Name, email, role and campus. Job title and phone are left off: they are
    optional, they are the fields nobody has to hand when setting up, and
    four columns is the most a row can hold and stay readable. Both are
    editable afterwards on the person's own record.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("job_title", "phone"):
            self.fields.pop(name, None)
        # Labels live in the table head on this screen, so the per-field help
        # text would be four copies of the same sentence down the page.
        for field in self.fields.values():
            field.help_text = ""

    def has_changed(self):
        """A row counts as filled only when an email address was typed.

        The email is the one field a staff invitation cannot do without -- it
        is where the set-a-password link goes -- so it is what decides whether
        a row is meant to exist. Without this, a row where somebody picked a
        role and then thought better of it would be reported as three missing
        fields rather than ignored.
        """
        return bool((self.data.get(self.add_prefix("email")) or "").strip())


class BaseStaffRowFormSet(forms.BaseFormSet):
    """Validates the batch as a batch.

    One thing no single row can see: two rows inviting the same address. The
    per-row check catches an address that already exists in the database; this
    catches the one being created twice in the same submission, which would
    otherwise fail on the second insert with the first already sent an email.
    """

    def filled_forms(self) -> list:
        return [form for form in self.forms if form.cleaned_data.get("email")]

    def clean(self):
        super().clean()
        if any(self.errors):
            return

        filled = self.filled_forms()
        if not filled:
            raise ValidationError("Add at least one person before saving.")

        # Keys read up front: `add_error` removes the field it names from that
        # form's cleaned_data, so a second pass would raise KeyError on a row
        # the first pass has already flagged.
        keyed = [(form, form.cleaned_data["email"].casefold()) for form in filled]
        seen: dict[str, int] = {}
        for position, (form, email) in enumerate(keyed, start=1):
            if email in seen:
                form.add_error(
                    "email",
                    f"Same address as row {seen[email]} above — remove one of them.",
                )
            else:
                seen[email] = position


#: Three blank rows to begin with: a principal and two bursars is the shape of
#: most first batches. `extra` is ignored once bound, so a failed submit does
#: not grow the table.
StaffRowFormSet = forms.formset_factory(
    StaffRowForm, formset=BaseStaffRowFormSet, extra=3, can_delete=False
)



class SupportForm(StyledFormMixin, forms.Form):
    """The platform owner's Help and support details: WhatsApp, email, live chat."""

    number = forms.CharField(
        label="Support WhatsApp number", max_length=20,
        widget=forms.TextInput(attrs={"type": "tel", "inputmode": "tel", "placeholder": "0813 551 3401"}),
    )
    email = forms.EmailField(label="Support email", widget=forms.EmailInput(attrs={"placeholder": "hello@theschoolcord.com"}))
    chat_url = forms.URLField(
        label="Live chat link", required=False, assume_scheme="https",
        help_text="Your Tawk.to direct chat link. Blank: no live chat.",
        widget=forms.URLInput(attrs={"placeholder": "https://tawk.to/chat/..."}),
    )

    def clean_number(self):
        from apps.core.support import whatsapp_digits

        digits = whatsapp_digits(self.cleaned_data["number"])
        if not digits:
            raise forms.ValidationError("Enter a phone number, like 0813 551 3401.")
        return digits

    def clean_chat_url(self):
        url = self.cleaned_data["chat_url"]
        if url and not url.startswith("https://"):
            raise forms.ValidationError("Use the https:// link from Tawk.to.")
        return url

    def save(self):
        from apps.founding.models import PioneerSettings

        settings = PioneerSettings.load()
        settings.support_whatsapp_number = self.cleaned_data["number"]
        settings.support_email = self.cleaned_data["email"]
        settings.live_chat_url = self.cleaned_data["chat_url"]
        settings.save(update_fields=["support_whatsapp_number", "support_email", "live_chat_url", "updated_at"])
