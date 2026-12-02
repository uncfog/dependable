"""Form helpers that keep hand-written forms on the design system, plus the
one form that creates a tenant from nothing.
"""

from __future__ import annotations

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.text import slugify

from apps.academics.models import Level
from apps.schools.models import COMMON_BANKS, Branch, School, StudentBand


class StyledFormMixin:
    """Apply the design-system input classes to every widget on a form.

    Saves repeating ``widget=forms.TextInput(attrs={"class": "field-input"})``
    on every field, and means a token change lands everywhere at once.
    ``setdefault`` is used so a field can still opt out by setting its own class.
    """

    #: Widgets that must not receive the text-input styling.
    _UNSTYLED = (
        forms.CheckboxInput,
        forms.CheckboxSelectMultiple,
        forms.RadioSelect,
        forms.FileInput,
        forms.HiddenInput,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, self._UNSTYLED):
                # A single checkbox and a list of them are the same control
                # drawn once or many times, so they take the same class.
                # ``CheckboxSelectMultiple`` passes its attrs down to every
                # sub-input, which is why one setdefault covers the whole list
                # -- without this the tick boxes on "Taught in" were the only
                # browser-default controls left in the app.
                if isinstance(
                    widget, (forms.CheckboxInput, forms.CheckboxSelectMultiple)
                ):
                    widget.attrs.setdefault("class", "field-checkbox")
                continue
            if isinstance(widget, forms.Textarea):
                widget.attrs.setdefault("class", "field-textarea")
                widget.attrs.setdefault("rows", 3)
            else:
                widget.attrs.setdefault("class", "field-input")


class BranchScopedForm(StyledFormMixin, forms.ModelForm):
    """Shared branch handling for records that belong to one campus.

    ``Branch.objects`` is tenant-scoped, so the choices are already limited to
    what the user may see. A principal has exactly one branch, so the field is
    pre-selected and there is nothing to decide; a school owner must pick.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "branch" in self.fields:
            branches = Branch.objects.filter(is_active=True)
            self.fields["branch"].queryset = branches
            self.fields["branch"].empty_label = None
            if self.instance.pk is None and len(branches) == 1:
                self.fields["branch"].initial = branches[0]

    @property
    def visible_branch_count(self) -> int:
        """How many branches this user can see -- drives whether labels need
        to be disambiguated by branch name."""
        return Branch.objects.count()


class SchoolSignupForm(StyledFormMixin, forms.Form):
    """Onboarding step 1: a school, its first campus, and its owner.

    The only form on the platform that runs with no tenant context at all --
    there is no tenant yet. Every queryset here therefore goes through
    ``all_objects``: the scoped managers would return nothing to an anonymous
    visitor, and a uniqueness check that cannot see the existing rows is not a
    uniqueness check.
    """

    #: What the first campus is called until the school renames it. Schools with
    #: one site never think about branches; schools with several rename this and
    #: add the others under Branches.
    DEFAULT_BRANCH_NAME = "Main Campus"

    school_name = forms.CharField(
        label="School name",
        max_length=200,
        widget=forms.TextInput(
            attrs={"placeholder": "Bright Future Academy", "autofocus": True}
        ),
    )
    full_name = forms.CharField(
        label="Your name",
        max_length=150,
        widget=forms.TextInput(attrs={"placeholder": "Your full name"}),
        help_text="The proprietor or whoever will own the account.",
    )
    email = forms.EmailField(
        label="Email address",
        widget=forms.EmailInput(
            attrs={"placeholder": "you@school.com", "autocomplete": "email"}
        ),
        help_text="You will sign in with this.",
    )
    town = forms.CharField(
        label="Town and state",
        max_length=120,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Warri, Delta State"}),
    )
    #: The bands a school runs. Each one picked creates that band's classes at
    #: the first campus, from the ladder in apps.academics.curriculum.
    sections = forms.TypedMultipleChoiceField(
        label="Sections you run (pick all that apply)",
        choices=[
            (Level.NURSERY, "Nursery"),
            (Level.PRIMARY, "Primary"),
            (Level.JUNIOR_SECONDARY, "Junior secondary"),
            (Level.SENIOR_SECONDARY, "Senior secondary"),
        ],
        coerce=int,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="We'll create the classes for you, e.g. Primary 1–6 and JSS 1–SSS 3.",
    )
    student_band = forms.ChoiceField(
        label="About how many students?",
        choices=StudentBand.choices,
        required=False,
        widget=forms.RadioSelect,
    )
    accept_terms = forms.BooleanField(
        label="I agree to the terms and privacy policy",
        error_messages={"required": "Tick the box to agree before you continue."},
    )
    password = forms.CharField(
        label="Password",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )
    password_confirm = forms.CharField(
        label="Confirm password",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    def clean_school_name(self):
        return " ".join(self.cleaned_data["school_name"].split())

    def clean_full_name(self):
        return " ".join(self.cleaned_data["full_name"].split())

    def clean_email(self):
        email = self.cleaned_data["email"].strip()
        User = get_user_model()
        if User.objects.filter(email__iexact=email).exists():
            raise ValidationError(
                "An account with that email already exists. Sign in instead, or "
                "use the password reset link if you have forgotten it."
            )
        return email

    def clean_password(self):
        password = self.cleaned_data["password"]
        # Run Django's configured validators here rather than at save time, so
        # a weak password is a field error on the form the user is looking at.
        validate_password(password)
        return password

    def clean(self):
        cleaned = super().clean()
        password = cleaned.get("password")
        confirm = cleaned.get("password_confirm")
        if password and confirm and password != confirm:
            self.add_error("password_confirm", "The two passwords do not match.")
        return cleaned

    # -- names ---------------------------------------------------------------

    @property
    def first_name(self) -> str:
        return self.cleaned_data["full_name"].split(" ")[0][:150]

    @property
    def last_name(self) -> str:
        """Everything after the first word. One-word names leave this blank."""
        parts = self.cleaned_data["full_name"].split(" ")
        return " ".join(parts[1:])[:150]

    def username(self) -> str:
        """A unique username derived from the email.

        The model still carries a username because ``AbstractUser`` does, but
        nothing asks the user for one -- they sign in with the email they typed.
        Collisions are resolved with a counter rather than by rejecting the
        signup, because two people at different schools sharing a local part is
        their business, not an error.
        """
        User = get_user_model()
        base = slugify(self.cleaned_data["email"].split("@")[0]) or "owner"
        base = base[:140]
        candidate, counter = base, 2
        while User.objects.filter(username__iexact=candidate).exists():
            candidate = f"{base}-{counter}"
            counter += 1
        return candidate

    # -- creation ------------------------------------------------------------

    @transaction.atomic
    def save(self):
        """Create the school, its first branch and the owner, or nothing at all.

        One transaction: a signup that produced a School with no owner would
        leave a tenant nobody can sign in to, and no screen from which to fix it.
        """
        from .roles import Role

        User = get_user_model()

        school = School.all_objects.create(
            name=self.cleaned_data["school_name"],
            contact_email=self.cleaned_data["email"],
            town=" ".join(self.cleaned_data.get("town", "").split()),
            student_band=self.cleaned_data.get("student_band", ""),
        )
        branch = Branch.all_objects.create(
            school=school, name=self.DEFAULT_BRANCH_NAME
        )
        sections = self.cleaned_data.get("sections") or []
        if sections:
            from apps.academics.curriculum import create_classes

            # One class per rung: a school that has not told us its arms gets
            # "SSS 1", not a guess at "SSS 1 Arts" and "SSS 1 Science".
            create_classes(school, branch, sections, streams=False)
        owner = User.objects.create_user(
            username=self.username(),
            email=self.cleaned_data["email"],
            password=self.cleaned_data["password"],
            first_name=self.first_name,
            last_name=self.last_name,
            role=Role.SCHOOL_OWNER,
            school=school,
            # Deliberately no branch: an owner sees every campus, and pinning
            # them to the first one would narrow them the day they open a second.
            branch=None,
            job_title="Proprietor",
        )
        return school, branch, owner


class SchoolProfileForm(StyledFormMixin, forms.ModelForm):
    """A school's own identity: what it is called, and what it looks like.

    The logo is optional on purpose -- most schools will never upload one, and
    the initial-in-a-square fallback is a real answer rather than a gap. Clearing
    the checkbox removes the file, which is the only way a school can undo a bad
    upload without asking us.

    ``can_manage_logo`` removes the logo field entirely rather than disabling it.
    A disabled input still posts nothing and still looks like a control, so a
    principal would see a file picker that silently did not work; removing the
    field means the form cannot accept a logo from them even if one is posted by
    hand. Who holds that capability is
    :attr:`~apps.core.permissions.Capability.MANAGE_SCHOOL_LOGO` -- the
    proprietor and the platform, never a principal.
    """

    #: Removing the logo, as a field of our own rather than
    #: ``ClearableFileInput``'s built-in checkbox.
    #:
    #: The stock widget renders "Currently: logos/x/y.png [ ] Clear  Change: […]"
    #: as loose text and inputs with nothing wrappable around them, so it cannot
    #: be styled into the control on screen -- and showing a school a file path
    #: where it expects to see its own logo was most of why nobody could find
    #: this. A plain ``FileInput`` plus this gives markup we own end to end.
    remove_logo = forms.BooleanField(
        required=False,
        label="Remove the current logo",
        help_text="Your school's initial is shown instead.",
    )

    class Meta:
        model = School
        fields = [
            "name", "logo", "contact_email", "contact_phone", "town",
            "bank_name", "bank_account_number", "bank_account_name",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "Bright Future Academy"}),
            "logo": forms.FileInput(
                attrs={
                    # The label beside it is the visible button -- see
                    # core/_logo_field.html -- so the input is hidden from sight
                    # and left in the tab order.
                    "class": "logo-file",
                    "accept": "image/png,image/jpeg,image/webp,image/svg+xml",
                }
            ),
            "contact_email": forms.EmailInput(
                attrs={"placeholder": "office@school.com", "autocomplete": "email"}
            ),
            "contact_phone": forms.TextInput(
                attrs={"placeholder": "0803 123 4567", "inputmode": "tel"}
            ),
            "town": forms.TextInput(attrs={"placeholder": "Warri, Delta State"}),
            "bank_name": forms.TextInput(attrs={"placeholder": "e.g. Wema"}),
            "bank_account_number": forms.TextInput(
                attrs={"inputmode": "numeric", "maxlength": "10", "autocomplete": "off"}
            ),
            "bank_account_name": forms.TextInput(attrs={"autocomplete": "off"}),
        }

    def __init__(self, *args, can_manage_logo: bool = True, **kwargs):
        super().__init__(*args, **kwargs)
        self.can_manage_logo = can_manage_logo
        if not can_manage_logo:
            # Removed, not disabled. A disabled input still looks like a control
            # and still posts nothing, so a principal would meet a file picker
            # that silently did not work; removing the fields means the form
            # cannot accept a logo from them even if one is posted by hand.
            del self.fields["logo"]
            del self.fields["remove_logo"]
        else:
            self.fields["logo"].label = "School logo"
        self.fields["name"].label = "School name"
        self.fields["contact_email"].label = "Office email"
        self.fields["contact_phone"].label = "Office phone"

    def clean_name(self):
        return " ".join(self.cleaned_data["name"].split())

    def save(self, commit=True):
        school = super().save(commit=False)
        # A new file wins over the tick. Somebody who chose a replacement *and*
        # left "remove" checked meant to replace it -- and the other reading
        # throws away the upload they just waited for.
        if (
            self.can_manage_logo
            and self.cleaned_data.get("remove_logo")
            and not self.files.get(self.add_prefix("logo"))
        ):
            school.logo.delete(save=False)
            school.logo = None
        if commit:
            school.save()
        return school


class PaymentAccountForm(StyledFormMixin, forms.ModelForm):
    """Where parents pay: the school's own bank account, as the owner types it.

    Nothing looks the account up -- the name is whatever the owner writes, which is
    why the screen asks for it exactly as the bank shows it. ``bank_choice`` is the
    row of common banks; "Other" lets them type one.
    """

    OTHER = "Other"

    bank_choice = forms.ChoiceField(
        label="Bank",
        choices=[(name, name) for name in COMMON_BANKS] + [(OTHER, OTHER)],
        widget=forms.RadioSelect,
    )
    other_bank = forms.CharField(
        label="Bank name", max_length=60, required=False,
        widget=forms.TextInput(attrs={"placeholder": "e.g. UBA, Fidelity, Opay"}),
    )

    class Meta:
        model = School
        fields = ["bank_account_number", "bank_account_name"]
        widgets = {
            "bank_account_number": forms.TextInput(
                attrs={"inputmode": "numeric", "autocomplete": "off",
                       "maxlength": "10", "pattern": "[0-9]{10}",
                       "placeholder": "0123456789"}
            ),
            "bank_account_name": forms.TextInput(
                attrs={"placeholder": "As the bank shows it", "autocomplete": "off"}
            ),
        }
        labels = {
            "bank_account_number": "Account number (10 digits)",
            "bank_account_name": "Account name",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("bank_account_number", "bank_account_name"):
            self.fields[name].required = True
        current = self.instance.bank_name if self.instance else ""
        if current:
            if current in COMMON_BANKS:
                self.initial.setdefault("bank_choice", current)
            else:
                self.initial.setdefault("bank_choice", self.OTHER)
                self.initial.setdefault("other_bank", current)

    def clean_bank_account_number(self):
        number = "".join(self.cleaned_data["bank_account_number"].split())
        if not (number.isdigit() and len(number) == 10):
            raise ValidationError("An account number is 10 digits.")
        return number

    def clean_bank_account_name(self):
        return " ".join(self.cleaned_data["bank_account_name"].split()).upper()

    def clean(self):
        cleaned = super().clean()
        choice = cleaned.get("bank_choice")
        if choice == self.OTHER:
            other = " ".join(cleaned.get("other_bank", "").split())
            if not other:
                self.add_error("other_bank", "Type the bank's name.")
            cleaned["bank_name"] = other
        else:
            cleaned["bank_name"] = choice or ""
        return cleaned

    def save(self, commit=True):
        school = super().save(commit=False)
        school.bank_name = self.cleaned_data["bank_name"]
        if commit:
            school.save(update_fields=[
                "bank_name", "bank_account_number", "bank_account_name", "updated_at",
            ])
        return school
