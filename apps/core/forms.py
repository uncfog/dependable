"""Form helpers that keep hand-written forms on the design system, plus the
one form that creates a tenant from nothing.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.utils.text import slugify

from apps.academics.models import Level
from apps.core.branding import PRODUCT_NAME
from apps.core.ng_places import StateCityMixin, place_text
from apps.schools.models import COMMON_BANKS, Branch, School, StudentBand


class BankCheckMixin:
    """Ask the bank about "where parents pay" whenever a form changes it.

    Runs on the server in ``clean()``, so the browser's own look-up (ui.js) is a
    convenience and never the source of truth. The outcome:

    - the bank knows the account: its name replaces what was typed, and the
      school is verified now;
    - the bank does not: a form error on the account number;
    - the bank could not be asked (no key, timeout): saved as typed, unverified,
      for the platform owner to confirm.

    Any change to the bank, number or name clears an earlier verification, so a
    verified school can never quietly point parents at a different account.
    """

    BANK_FIELDS = ("bank_name", "bank_account_number", "bank_account_name")

    #: Set by ``check_bank``: what to say after saving, and the new verification.
    bank_message = ""
    _bank_changed = False
    _bank_verified_at = None

    def check_bank(self, cleaned):
        from django.utils import timezone

        from apps.schools import bank_lookup

        before = {f: (getattr(self.instance, f, "") or "") for f in self.BANK_FIELDS}
        after = {f: (cleaned.get(f, before[f]) or "") for f in self.BANK_FIELDS}
        same_account = (
            before["bank_name"].strip().lower() == after["bank_name"].strip().lower()
            and before["bank_account_number"] == after["bank_account_number"]
        )
        if same_account and before["bank_account_name"].upper() == after["bank_account_name"].upper():
            return  # untouched: keep whatever verification there was
        self._bank_changed = True
        self._bank_verified_at = None
        if not (after["bank_name"] and after["bank_account_number"]):
            return
        if self.errors.get("bank_account_number"):
            return
        result = bank_lookup.resolve(after["bank_name"], after["bank_account_number"])
        if result.found:
            cleaned["bank_account_name"] = result.account_name
            self._bank_verified_at = timezone.now()
            self.bank_message = f"The bank confirmed this account: {result.account_name}."
        elif result.status == bank_lookup.NOT_FOUND:
            self.add_error("bank_account_number", result.message)
        else:
            if not after["bank_account_name"]:
                self.add_error("bank_account_name", "Enter the account name exactly as the bank shows it.")
            self.bank_message = (
                f"{result.message} Saved. {PRODUCT_NAME} will confirm this account "
                "before parents can pay."
            )

    def apply_bank_check(self, school):
        if self._bank_changed:
            school.bank_verified_at = self._bank_verified_at
        return school


class MoneyInput(forms.TextInput):
    """A naira amount, typed with commas as you go (``static/js/money.js``).

    A text box rather than ``type=number``, which refuses the commas and on some
    phones the naira sign. The script shows "50,000"; the server takes that or
    plain digits (:class:`MoneyField`). The placeholder is an example in grey,
    never something that could pass for a value.
    """

    input_type = "text"

    def __init__(self, attrs=None):
        base = {
            "inputmode": "decimal",
            "autocomplete": "off",
            "data-money": "",
            "placeholder": "e.g. 50,000",
        }
        base.update(attrs or {})
        super().__init__(base)

    def format_value(self, value):
        """A saved amount shows as the script would have typed it: 50,000."""
        if value in (None, ""):
            return None
        try:
            amount = Decimal(str(value).replace(",", ""))
        except InvalidOperation:
            return str(value)
        if amount == amount.to_integral_value():
            return f"{amount:,.0f}"
        return f"{amount:,.2f}"


def clean_money_text(value) -> str:
    """"₦ 50,000.00" -> "50000.00". Anything else is left for the field to refuse."""
    return re.sub(r"[\s,₦]", "", str(value or ""))


class MoneyField(forms.DecimalField):
    """A ``DecimalField`` that takes "₦50,000" as well as "50000"."""

    widget = MoneyInput

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("max_digits", 12)
        kwargs.setdefault("decimal_places", 2)
        super().__init__(*args, **kwargs)

    def to_python(self, value):
        return super().to_python(clean_money_text(value) if value is not None else value)

    def widget_attrs(self, widget):
        # Not DecimalField's step/min: those belong to number inputs, and "min" on a
        # text box only confuses a screen reader.
        return {}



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


class SchoolSignupForm(StyledFormMixin, StateCityMixin):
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
    #: Asked as on the Founding School Cohort application, so the team can reach
    #: the school and knows how it takes fees today. Saved on the school (phone)
    #: and its go-live record (the other two).
    phone = forms.CharField(
        label="Phone number (WhatsApp)",
        max_length=20,
        widget=forms.TextInput(
            attrs={"placeholder": "0803 123 4567", "autocomplete": "tel", "inputmode": "tel"}
        ),
        error_messages={"required": "Enter a phone number we can reach you on."},
    )
    collects_fees = forms.ChoiceField(
        label="How do you collect fees today?",
        choices=[],
        widget=forms.RadioSelect,
        error_messages={"required": "Pick how you collect fees today."},
    )
    biggest_problem = forms.CharField(
        label="Your biggest problem with fees (optional)",
        required=False,
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "e.g. Parents say they paid and we can't find it"}),
    )
    accept_terms = forms.BooleanField(
        label="I agree to the terms and privacy policy",
        error_messages={"required": "Tick the box to agree before you continue."},
    )
    #: The founding schools' side of the deal.
    give_back = forms.BooleanField(
        label="I'll give feedback and a testimonial",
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

    def clean_phone(self):
        from apps.students.validators import normalise_phone

        phone = normalise_phone(self.cleaned_data["phone"])
        if len(phone) != 11 or not phone.startswith("0"):
            raise ValidationError("Enter an 11-digit phone number, like 0803 123 4567.")
        return phone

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

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Where the school is: optional here, as the town was.
        self.setup_state_city(required=False)
        from apps.founding.models import CollectsFees

        self.fields["collects_fees"].choices = CollectsFees.choices

    def clean(self):
        cleaned = self.clean_state_city(super().clean())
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

    def save(self):
        """Create the school, its first branch and the owner, or nothing at all.

        One transaction (see :mod:`apps.core.school_setup`): a signup that
        produced a School with no owner would leave a tenant nobody can sign in
        to, and no screen from which to fix it.
        """
        from .school_setup import create_school_with_owner

        return create_school_with_owner(
            school_name=self.cleaned_data["school_name"],
            email=self.cleaned_data["email"],
            first_name=self.first_name,
            last_name=self.last_name,
            town=place_text(self.cleaned_data.get("city", ""), self.cleaned_data.get("state", "")),
            state=self.cleaned_data.get("state", ""),
            city=self.cleaned_data.get("city", ""),
            student_band=self.cleaned_data.get("student_band", ""),
            sections=self.cleaned_data.get("sections") or [],
            password=self.cleaned_data["password"],
            username=self.username(),
        )


class SchoolProfileForm(BankCheckMixin, StyledFormMixin, forms.ModelForm):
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
        # Where parents pay has one home, Me > School account (PaymentAccountForm).
        fields = ["name", "logo", "contact_email", "contact_phone", "town"]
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

    def clean_bank_account_name(self):
        return " ".join((self.cleaned_data.get("bank_account_name") or "").split()).upper()

    def clean(self):
        cleaned = super().clean()
        self.check_bank(cleaned)
        return cleaned

    def save(self, commit=True):
        school = self.apply_bank_check(super().save(commit=False))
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


class PaymentAccountForm(BankCheckMixin, StyledFormMixin, forms.ModelForm):
    """Where parents pay: the school's own bank account, as the owner types it.

    Nothing looks the account up -- the name is whatever the owner writes, which is
    why the screen asks for it exactly as the bank shows it. ``bank_choice`` is the
    row of common banks; "Other" lets them type one.
    """

    OTHER = "Other"

    bank_choice = forms.ChoiceField(
        label="Bank",
        choices=[("", "Choose your bank")] + [(name, name) for name in COMMON_BANKS] + [(OTHER, OTHER)],
        widget=forms.Select,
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
        from apps.schools import bank_lookup

        self.fields["bank_account_number"].required = True
        # With account checks on, the bank supplies the name; without, the
        # owner must type it as the bank shows it.
        self.fields["bank_account_name"].required = not bank_lookup.is_configured()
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
        self.check_bank(cleaned)
        return cleaned

    def save(self, commit=True):
        school = super().save(commit=False)
        school.bank_name = self.cleaned_data["bank_name"]
        self.apply_bank_check(school)
        if commit:
            school.save(update_fields=[
                "bank_name", "bank_account_number", "bank_account_name",
                "bank_verified_at", "updated_at",
            ])
        return school
