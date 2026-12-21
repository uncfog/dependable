"""Start setup and go live: the new way in.

What must hold: Start setup is off until switched on; a school that starts
setup is in setup mode and cannot take money; its price comes from what it
imported; a clear payment makes it live and takes a place; a payment with no
place left is marked for refund and changes nothing else.
"""

from __future__ import annotations

import hashlib
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.academics.models import Class, Level
from apps.core.roles import Role
from apps.core.tests_auth import after_signup, signup_post
from apps.fees.models import FeeComponent, FeeStructure, Term, TermSequence
from apps.schools.models import Branch, School, SchoolStatus
from apps.students.models import Sex, Student

from . import golive
from .matching import match_alert, resolve_go_live_auto
from .models import (
    AlertStatus, BankAlert, EventKind, FoundingEvent, GoLive, GoLiveStatus, PioneerApplication,
    PioneerSettings, Status,
)
from .places import button, places_left
from .testing import make_application

User = get_user_model()


def open_setup(**fields):
    s = PioneerSettings.load()
    s.bank_name, s.account_number, s.account_name = "Zenith Bank", "1234567890", "SchoolCord Ltd"
    for key, value in fields.items():
        setattr(s, key, value)
    s.save()
    return s


def setup_school(name="Bright Star Academy", students=10, fee=150_000):
    """A school in setup mode with ``students`` children charged ``fee`` this term."""
    school = School.all_objects.create(name=name, status=SchoolStatus.SETUP, contact_email="owner@bright.test")
    branch = Branch.all_objects.create(school=school, name="Main Campus")
    owner = User.objects.create_user(
        f"owner{school.pk}", email=f"owner{school.pk}@bright.test", password="pw-long-enough-123",
        role=Role.SCHOOL_OWNER, school=school, first_name="Ngozi", last_name="Okonkwo",
    )
    klass = Class.all_objects.create(branch=branch, name="Primary 1", level=Level.PRIMARY, year_in_level=1)
    term = Term.all_objects.create(
        branch=branch, name="Second Term", academic_year="2026/2027", sequence=TermSequence.SECOND, is_current=True,
    )
    structure = FeeStructure.all_objects.create(school_class=klass, term=term)
    FeeComponent.all_objects.create(fee_structure=structure, name="Tuition", amount=Decimal(fee))
    for n in range(students):
        Student.all_objects.create(
            branch=branch, school_class=klass, admission_number=f"S/{n}",
            first_name=f"Child{n}", last_name="Okafor", sex=Sex.FEMALE,
        )
    go_live = golive.start(school, agreed=True)
    return school, owner, go_live


def alert(amount, sender, when=None):
    when = when or timezone.now()
    key = hashlib.sha256(f"{amount}{sender}{when.isoformat()}".encode()).hexdigest()
    return BankAlert.objects.create(
        fingerprint=key, raw_text="test", amount=Decimal(amount), sender_name=sender, occurred_at=when,
    )


class StartSetupSignupTests(TestCase):
    def test_start_setup_makes_a_school_in_setup_mode(self):
        open_setup()
        page = self.client.get(reverse("core:signup"))
        self.assertContains(page, "feedback and a testimonial")
        response = self.client.post(reverse("core:signup"), signup_post(give_back="on", state="Delta", city="Delta|Uvwie"))
        self.assertRedirects(response, after_signup(reverse("founding:go_live")), fetch_redirect_response=False)
        school = School.all_objects.get(name="Bright Star Academy")
        self.assertEqual(school.status, SchoolStatus.SETUP)
        self.assertEqual(school.town, "Uvwie, Delta State")
        self.assertIsNotNone(school.go_live.agreed_at)
        self.assertEqual(FoundingEvent.objects.filter(kind=EventKind.SETUP_STARTED).count(), 1)
        self.assertEqual(places_left(), 15)  # starting setup takes no place

    def test_the_feedback_box_is_required(self):
        open_setup()
        response = self.client.post(reverse("core:signup"), signup_post(give_back=""))
        self.assertEqual(response.status_code, 200)
        self.assertIn("give_back", response.context["form"].errors)
        self.assertFalse(School.all_objects.exists())

    def test_full_sends_to_the_waitlist(self):
        open_setup(total_places=1)
        make_application(status=Status.ONBOARDED)
        self.assertRedirects(self.client.get(reverse("core:signup")), reverse("founding:apply"))


class ButtonTests(TestCase):
    def test_join_the_pioneers_leads_to_signup_when_open(self):
        open_setup()
        b = button()
        self.assertEqual((b["label"], b["href"]), ("Join the Founding School Cohort", reverse("core:signup")))
        self.assertEqual(b["line"], "Only 15 schools this term · set up in minutes")



class OneFrontDoorTests(TestCase):
    """The Pioneers form leads straight to sign-up; there is no switch."""

    def test_the_form_sends_visitors_to_signup(self):
        open_setup()
        self.assertRedirects(self.client.get(reverse("founding:apply")), reverse("core:signup"))
        response = self.client.post(reverse("founding:apply"), {"school_name": "X"})
        self.assertRedirects(response, reverse("core:signup"))
        self.assertFalse(PioneerApplication.objects.exists())

    def test_signup_says_join_the_pioneers_with_places_left(self):
        open_setup()
        page = self.client.get(reverse("core:signup"))
        self.assertContains(page, '<p class="sc-eyebrow">Go live</p>')
        self.assertContains(page, "Only 15 schools this term")

    def test_full_group_keeps_the_form_as_the_waitlist(self):
        open_setup(total_places=0)
        page = self.client.get(reverse("founding:apply"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Join the waiting list")

    def test_closed_group_shows_the_waitlist_and_next_date(self):
        open_setup(cohort_closes_on=date(2026, 1, 1), next_cohort_opens_on=date(2027, 1, 11))
        b = button()
        self.assertTrue(b["waitlist"])
        self.assertEqual(b["line"], "Next group opens 11 January · set up in minutes")


class GoLiveScreenTests(TestCase):
    def test_price_comes_from_imported_fees(self):
        open_setup()
        school, owner, go_live = setup_school(students=100, fee=150_000)  # ₦15M a term: tier 2
        self.client.force_login(owner)
        page = self.client.get(reverse("founding:go_live"))
        # The four passes at tier 2's ₦60,000 a term; where to pay comes after a pick.
        self.assertContains(page, "Tier 2")
        for price in ("₦10,000", "₦24,000", "₦60,000", "₦160,000"):
            self.assertContains(page, price)
        self.assertNotContains(page, "1234567890")
        self.client.post(reverse("founding:choose_pass"), {"pass": "term"})
        page = self.client.get(reverse("founding:go_live"))
        self.assertContains(page, "Step 3 of 4")
        self.assertContains(page, "1234567890")
        go_live.refresh_from_db()
        self.assertEqual((go_live.students, go_live.fees_per_term, go_live.amount_due), (100, 15_000_000, 36_000))
        self.assertIsNotNone(go_live.price_valid_until)
        self.assertEqual(FoundingEvent.objects.filter(kind=EventKind.GO_LIVE_VIEWED).count(), 1)
        self.client.get(reverse("founding:go_live"))
        self.assertEqual(FoundingEvent.objects.filter(kind=EventKind.GO_LIVE_VIEWED).count(), 1)

    def test_the_owner_gives_the_paying_account_name_here(self):
        open_setup()
        school, owner, go_live = setup_school(students=100, fee=150_000)
        self.client.force_login(owner)
        self.client.post(reverse("founding:choose_pass"), {"pass": "week"})
        page = self.client.get(reverse("founding:go_live"))
        self.assertContains(page, "Paying from (name on the account)")
        response = self.client.post(reverse("founding:go_live"), {"paying_account_name": "  Ada   Obi "})
        self.assertRedirects(response, reverse("founding:go_live") + "?saved=1", fetch_redirect_response=False)
        go_live.refresh_from_db()
        self.assertEqual(go_live.paying_account_name, "Ada Obi")
        self.assertEqual(go_live.payer_names[0], "Ada Obi")

    def test_nothing_imported_asks_for_an_import(self):
        open_setup()
        school, owner, go_live = setup_school(students=0)
        self.client.force_login(owner)
        page = self.client.get(reverse("founding:go_live"))
        self.assertContains(page, reverse("onboarding:index"))
        self.assertNotContains(page, "Due now")

    def test_a_live_school_is_sent_home(self):
        school, owner, go_live = setup_school()
        GoLive.objects.filter(pk=go_live.pk).update(status=GoLiveStatus.LIVE)
        School.all_objects.filter(pk=school.pk).update(status=SchoolStatus.ACTIVE)
        self.client.force_login(owner)
        self.assertEqual(self.client.get(reverse("founding:go_live")).status_code, 302)

    def test_setup_mode_cannot_take_payments(self):
        school, owner, go_live = setup_school()
        self.client.force_login(owner)
        refused = self.client.post(reverse("payments:record"), {})
        self.assertEqual(refused.status_code, 403)
        self.assertContains(refused, "Go live first", status_code=403)
        # The record screen doesn't open either, so nobody fills in a form that
        # can't be saved; the payments list stays readable.
        self.assertEqual(self.client.get(reverse("payments:record")).status_code, 403)
        self.assertEqual(self.client.get(reverse("payments:index")).status_code, 200)

    def test_setup_banner(self):
        school, owner, go_live = setup_school()
        self.client.force_login(owner)
        page = self.client.get(reverse("onboarding:index"))
        self.assertContains(page, "Not live yet")
        self.assertContains(page, reverse("founding:go_live"))


class GoLivePaymentTests(TestCase):
    def priced(self, **kwargs):
        open_setup()
        school, owner, go_live = setup_school(**kwargs)
        golive.price(go_live)
        golive.choose_pass(go_live, "term")  # tier 2: ₦60,000 a term, ₦36,000 at the founding price
        go_live.refresh_from_db()
        return school, go_live

    def test_a_clear_payment_makes_the_school_live(self):
        school, go_live = self.priced(students=100, fee=150_000)
        a = alert(36_000, "BRIGHT STAR ACADEMY")
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(match_alert(a), AlertStatus.MATCHED)
        self.assertTrue(any("is live" in m.subject for m in mail.outbox))
        go_live.refresh_from_db()
        school.refresh_from_db()
        self.assertEqual(go_live.status, GoLiveStatus.LIVE)
        self.assertEqual(school.status, SchoolStatus.ACTIVE)
        self.assertEqual((go_live.price_hold_terms, go_live.increase_cap_percent), (3, 15))
        self.assertEqual(places_left(), 14)
        self.assertEqual(FoundingEvent.objects.filter(kind=EventKind.DEPOSIT_PAID).count(), 1)

    def test_the_wrong_amount_does_nothing(self):
        school, go_live = self.priced(students=100, fee=150_000)
        self.assertEqual(match_alert(alert(19_000, "BRIGHT STAR ACADEMY")), AlertStatus.UNMATCHED)
        go_live.refresh_from_db()
        self.assertEqual(go_live.status, GoLiveStatus.SETUP)

    def test_no_place_left_means_a_refund_not_live(self):
        school, go_live = self.priced(students=100, fee=150_000)
        PioneerSettings.objects.filter(pk=1).update(total_places=1)
        make_application(status=Status.ONBOARDED)
        match_alert(alert(36_000, "BRIGHT STAR ACADEMY"))
        go_live.refresh_from_db()
        school.refresh_from_db()
        self.assertEqual(go_live.status, GoLiveStatus.NO_PLACE)
        self.assertEqual(school.status, SchoolStatus.SETUP)
        self.assertIn("refund due", go_live.admin_note)

    def test_not_theirs_puts_it_back(self):
        school, go_live = self.priced(students=100, fee=150_000)
        a = alert(36_000, "BRIGHT STAR ACADEMY")
        match_alert(a)
        answer = resolve_go_live_auto(a.pk, go_live.pk, confirm=False)
        self.assertIn("back in setup", answer)
        go_live.refresh_from_db()
        school.refresh_from_db()
        self.assertEqual((go_live.status, school.status), (GoLiveStatus.SETUP, SchoolStatus.SETUP))
        self.assertEqual(places_left(), 15)

    def test_a_payment_before_the_price_was_seen_is_not_matched(self):
        open_setup()
        school, owner, go_live = setup_school(students=100, fee=150_000)
        go_live.amount_due = 36_000
        go_live.save()
        self.assertEqual(match_alert(alert(36_000, "BRIGHT STAR ACADEMY")), AlertStatus.UNMATCHED)

    def test_paid_late_asks_you(self):
        school, go_live = self.priced(students=100, fee=150_000)
        late = go_live.price_valid_until + timedelta(days=1)
        self.assertEqual(match_alert(alert(36_000, "BRIGHT STAR ACADEMY", when=late)), AlertStatus.NEAR)
        go_live.refresh_from_db()
        self.assertEqual(go_live.status, GoLiveStatus.SETUP)


class ParentsCanPayASetupSchoolTests(TestCase):
    """Parents pay before go-live; the school sees who once it goes live."""

    def test_listed_once_bank_verified(self):
        from apps.parents import services

        school, owner, go_live = setup_school()
        self.assertFalse(services.school_takes_parents(school))
        school.bank_verified_at = timezone.now()
        self.assertTrue(services.school_takes_parents(school))
