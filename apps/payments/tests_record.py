"""The one "Record a payment" screen: one child, several, the confirm step, the
duplicate check, and the old addresses that now lead to it."""

from __future__ import annotations

import re
import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.audit.models import AuditEvent
from apps.core.roles import Role
from apps.fees.models import Term
from apps.schools.models import SchoolModule
from apps.students import fees
from apps.students.models import Student

from . import allocation, duplicates
from .models import (
    Payment,
    PaymentSource,
    PaymentStatus,
    PaymentTransaction,
    TransactionKind,
)
from .tests_allocation import build_other_school, build_school

D = Decimal
TOKEN = re.compile(r'name="token" value="([^"]+)"')


def details(children, **extra) -> dict:
    """Step one, filled in as a person would."""
    data = {
        "children": [str(c.pk) for c in children],
        "amount": "20,000",
        "method": "cash",
        "reference": "",
        "date_paid": timezone.localdate().strftime("%d/%m/%Y"),
        "label": "school_fees",
        "note": "",
        "share_mode": "proportional",
    }
    data.update(extra)
    return data


def review(client, children, **extra):
    data = details(children, **extra)
    data["step"] = "review"
    return client.post(reverse("payments:record"), data)


def token_in(response) -> str:
    match = TOKEN.search(response.content.decode())
    assert match, "No confirm step on the page."
    return match.group(1)


def record_payment(client, children, *, action="confirm", save_extra=None, **extra):
    """Both steps: check it, then press "Record it" (or "Save for checking later")."""
    response = review(client, children, **extra)
    if response.status_code != 200:
        return response
    data = {"step": "save", "token": token_in(response), "action": action}
    data.update(save_extra or {})
    return client.post(reverse("payments:record"), data)


class RecordTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        for key, value in build_school().items():
            setattr(cls, key, value)

    def owed(self, student):
        return fees.position_for(Student.all_objects.get(pk=student.pk)).total_owed


class OneChildTests(RecordTestCase):
    def test_the_screen_opens_empty(self):
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("payments:record"))
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertEqual(form.students, [])
        self.assertIsNone(form["amount"].value())
        self.assertIsNone(form["method"].value())
        self.assertNotContains(response, 'name="children"')

    def test_a_student_in_the_url_is_picked_and_nothing_else(self):
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("payments:record") + f"?student={self.ada.pk}")
        self.assertEqual(response.context["form"].students, [self.ada])
        self.assertIsNone(response.context["form"]["amount"].value())
        self.assertContains(response, "Ada Obi")

    def test_cash_confirmed_now_counts_at_once(self):
        self.client.force_login(self.bursar)
        response = record_payment(self.client, [self.ada])
        payment = Payment.all_objects.get()
        self.assertRedirects(response, reverse("payments:recorded", args=[payment.pk]))
        self.assertEqual(payment.status, PaymentStatus.CONFIRMED)
        self.assertEqual(payment.amount, D("20000"))
        self.assertEqual(payment.confirmed_by, self.bursar)
        self.assertEqual(payment.transaction.kind, TransactionKind.INDIVIDUAL)
        self.assertEqual(self.owed(self.ada), D("30000"))

    def test_the_confirm_step_saves_nothing(self):
        self.client.force_login(self.bursar)
        response = review(self.client, [self.ada])
        self.assertContains(response, "Yes, I received it")
        self.assertContains(response, "Save for checking later")
        self.assertContains(response, "₦20,000")
        self.assertContains(response, "₦30,000")  # balance after
        self.assertFalse(Payment.all_objects.exists())

    def test_a_transfer_says_its_in_the_bank(self):
        self.client.force_login(self.bursar)
        response = review(self.client, [self.ada], method="transfer", reference="FT123")
        self.assertContains(response, "Yes, it's in the bank. Record it")

    def test_saved_for_checking_waits_and_does_not_count(self):
        self.client.force_login(self.bursar)
        response = record_payment(self.client, [self.ada], action="later")
        payment = Payment.all_objects.get()
        self.assertRedirects(response, reverse("payments:recorded", args=[payment.pk]))
        self.assertEqual(payment.status, PaymentStatus.PENDING)
        self.assertIsNone(payment.confirmed_by)
        self.assertEqual(self.owed(self.ada), D("50000"))
        page = self.client.get(response["Location"])
        self.assertContains(page, "Saved for checking")

    def test_a_transfer_or_pos_needs_a_reference(self):
        self.client.force_login(self.bursar)
        for method in ("transfer", "pos"):
            response = review(self.client, [self.ada], method=method, reference="")
            self.assertEqual(response.status_code, 400)
            self.assertIn("reference", response.context["form"].errors)
        response = review(self.client, [self.ada], method="cash", reference="")
        self.assertEqual(response.status_code, 200)

    def test_cash_drops_any_reference(self):
        self.client.force_login(self.bursar)
        record_payment(self.client, [self.ada], method="cash", reference="IGNORED")
        self.assertEqual(Payment.all_objects.get().reference, "")

    def test_a_method_has_to_be_chosen(self):
        self.client.force_login(self.bursar)
        response = review(self.client, [self.ada], method="")
        self.assertEqual(response.status_code, 400)
        self.assertIn("method", response.context["form"].errors)

    def test_no_child_is_refused(self):
        self.client.force_login(self.bursar)
        response = review(self.client, [])
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "Find the child this payment is for", status_code=400)

    def test_more_than_owed_is_refused(self):
        self.client.force_login(self.bursar)
        response = review(self.client, [self.ada], amount="50,001")
        self.assertEqual(response.status_code, 400)
        self.assertIn("more than Ada Obi owes", str(response.context["form"].errors["amount"]))

    def test_more_than_owed_counts_money_already_waiting(self):
        Payment.all_objects.create(
            branch=self.north, student=self.ada, term=self.n_term, amount=D("40000"),
            status=PaymentStatus.PENDING, source=PaymentSource.PARENT,
        )
        self.client.force_login(self.bursar)
        response = review(self.client, [self.ada], amount="10,001")
        self.assertEqual(response.status_code, 400)
        self.assertIn("already waiting to be checked", str(response.context["form"].errors["amount"]))

    def test_an_owner_may_keep_the_difference_as_credit(self):
        self.client.force_login(self.owner)
        record_payment(self.client, [self.ada], amount="60000", allow_credit="on")
        self.assertEqual(fees.position_for(self.ada).credit, D("10000"))

    def test_a_bursar_cannot_choose_credit(self):
        self.client.force_login(self.bursar)
        response = review(self.client, [self.ada], amount="60000", allow_credit="on")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Payment.all_objects.exists())

    def test_commas_and_the_naira_sign_are_read(self):
        self.client.force_login(self.bursar)
        record_payment(self.client, [self.ada], amount="₦12,500.50")
        self.assertEqual(Payment.all_objects.get().amount, D("12500.50"))

    def test_plain_digits_still_work(self):
        self.client.force_login(self.bursar)
        record_payment(self.client, [self.ada], amount="12500")
        self.assertEqual(Payment.all_objects.get().amount, D("12500"))


class GuardTests(RecordTestCase):
    def test_sending_the_confirm_step_twice_records_once(self):
        self.client.force_login(self.bursar)
        response = review(self.client, [self.ada])
        data = {"step": "save", "token": token_in(response), "action": "confirm"}
        first = self.client.post(reverse("payments:record"), data)
        second = self.client.post(reverse("payments:record"), data)
        self.assertEqual(Payment.all_objects.count(), 1)
        self.assertEqual(second["Location"], first["Location"])

    def test_a_stale_page_is_refused(self):
        self.client.force_login(self.bursar)
        response = review(self.client, [self.ada])
        token = token_in(response)
        # Someone else records a payment for Ada meanwhile.
        Payment.all_objects.create(
            branch=self.north, student=self.ada, term=self.n_term, amount=D("1000"),
            method="cash",
        )
        response = self.client.post(
            reverse("payments:record"), {"step": "save", "token": token, "action": "confirm"}
        )
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "changed since you opened this page", status_code=409)
        self.assertEqual(Payment.all_objects.count(), 1)

    def test_a_tampered_token_saves_nothing(self):
        self.client.force_login(self.bursar)
        response = self.client.post(
            reverse("payments:record"), {"step": "save", "token": "nonsense", "action": "confirm"}
        )
        self.assertRedirects(response, reverse("payments:record"))
        self.assertFalse(Payment.all_objects.exists())

    def test_another_persons_page_cannot_be_saved(self):
        self.client.force_login(self.bursar)
        token = token_in(review(self.client, [self.ada]))
        self.client.force_login(self.principal)
        self.client.post(
            reverse("payments:record"), {"step": "save", "token": token, "action": "confirm"}
        )
        self.assertFalse(Payment.all_objects.exists())

    def test_change_something_goes_back_filled_in(self):
        self.client.force_login(self.bursar)
        token = token_in(review(self.client, [self.ada], amount="7,000"))
        response = self.client.post(reverse("payments:record"), {"step": "edit", "token": token})
        self.assertEqual(response.context["step"], "form")
        self.assertEqual(response.context["form"].students, [self.ada])
        self.assertContains(response, "7,000")


class ScopeTests(RecordTestCase):
    def test_a_bursar_cannot_record_for_another_campus(self):
        self.client.force_login(self.bursar)
        response = review(self.client, [self.sade])
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Payment.all_objects.exists())

    def test_another_schools_child_names_nobody(self):
        other = build_other_school()
        self.client.force_login(self.owner)
        response = review(self.client, [other])
        self.assertEqual(response.status_code, 400)

    def test_the_search_is_this_campus_only(self):
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("payments:record_search"), {"q": "Obi"})
        names = [r["name"] for r in response.json()["results"]]
        self.assertIn("Ada Obi", names)
        self.assertNotIn("Sade Obi", names)
        self.assertLessEqual(len(names), 5)

    def test_an_owner_searches_every_campus(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("payments:record_search"), {"q": "Sade"})
        self.assertEqual([r["name"] for r in response.json()["results"]], ["Sade Obi"])

    def test_the_search_finds_by_admission_number_class_and_parent(self):
        Student.all_objects.filter(pk=self.ada.pk).update(parent_name="Ngozi Eze")
        self.client.force_login(self.bursar)
        for query, expected in (("A1", "Ada Obi"), ("Ngozi", "Ada Obi")):
            response = self.client.get(reverse("payments:record_search"), {"q": query})
            self.assertIn(expected, [r["name"] for r in response.json()["results"]])
        response = self.client.get(reverse("payments:record_search"), {"q": "JSS 1"})
        self.assertTrue(response.json()["results"])
        first = response.json()["results"][0]
        self.assertEqual(set(first) >= {"balance_label", "cls", "owed"}, True)

    def test_an_account_without_record_rights_is_refused(self):
        from apps.core import permissions

        self.client.force_login(self.bursar)
        if True:
            original = permissions.ROLE_CAPABILITIES[Role.BURSAR]
            permissions.ROLE_CAPABILITIES[Role.BURSAR] = frozenset(
                c for c in original if c != permissions.Capability.RECORD_PAYMENTS
            )
            try:
                self.assertEqual(self.client.get(reverse("payments:record")).status_code, 403)
                self.assertEqual(
                    self.client.get(reverse("payments:record_search"), {"q": "Ada"}).status_code,
                    403,
                )
            finally:
                permissions.ROLE_CAPABILITIES[Role.BURSAR] = original

    def test_signed_out_is_sent_to_sign_in(self):
        response = self.client.get(reverse("payments:record"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response["Location"])


class SeveralChildrenTests(RecordTestCase):
    def save(self, children, user=None, **extra):
        self.client.force_login(user or self.bursar)
        return record_payment(self.client, children, **extra)

    def shares(self):
        return {p.student_id: p.amount for p in Payment.all_objects.exclude(status="void")}

    def test_in_proportion_is_the_default(self):
        Payment.all_objects.create(
            branch=self.north, student=self.bola, term=self.n_term, amount=D("25000"),
        )
        self.save([self.ada, self.bola], amount="30,000", share_mode="")
        txn = PaymentTransaction.all_objects.get(kind=TransactionKind.FAMILY)
        self.assertEqual(txn.amount, D("30000"))
        shares = {p.student_id: p.amount for p in txn.shares()}
        # Ada owes 50,000 and Bola 25,000: two parts to one.
        self.assertEqual(shares, {self.ada.pk: D("20000"), self.bola.pk: D("10000")})

    def test_oldest_debt_first(self):
        self.save([self.ada, self.bola], amount="60000", share_mode="oldest")
        shares = sorted(self.shares().values())
        self.assertEqual(shares, [D("10000"), D("50000")])

    def test_equally(self):
        self.save([self.ada, self.bola, self.chidi], amount="30000", share_mode="equal")
        self.assertEqual(sorted(self.shares().values()), [D("10000")] * 3)

    def test_custom_amounts(self):
        self.save(
            [self.ada, self.bola], amount="25,000", share_mode="custom",
            **{f"share_{self.ada.pk}": "5,000", f"share_{self.bola.pk}": "20,000"},
        )
        self.assertEqual(self.shares(), {self.ada.pk: D("5000"), self.bola.pk: D("20000")})

    def test_custom_shares_must_add_up(self):
        self.client.force_login(self.bursar)
        response = review(
            self.client, [self.ada, self.bola], amount="25000", share_mode="custom",
            **{f"share_{self.ada.pk}": "5000", f"share_{self.bola.pk}": "10000"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Shared ₦15,000 of ₦25,000", str(response.context["form"].errors["amount"]))
        self.assertFalse(PaymentTransaction.all_objects.filter(kind="family").exists())

    def test_a_custom_share_above_what_a_child_owes_is_refused(self):
        self.client.force_login(self.bursar)
        response = review(
            self.client, [self.ada, self.bola], amount="60000", share_mode="custom",
            **{f"share_{self.ada.pk}": "55000", f"share_{self.bola.pk}": "5000"},
        )
        self.assertEqual(response.status_code, 400)

    def test_more_than_they_owe_together_is_refused(self):
        self.client.force_login(self.bursar)
        response = review(self.client, [self.ada, self.bola], amount="100,001")
        self.assertEqual(response.status_code, 400)
        self.assertIn("more than these children owe together", str(response.context["form"].errors))

    def test_an_owner_may_keep_the_rest_as_credit(self):
        self.save([self.ada, self.bola], user=self.owner, amount="110000", allow_credit="on")
        self.assertEqual(sum(self.shares().values()), D("110000"))
        self.assertEqual(fees.position_for(self.ada).credit, D("10000"))

    def test_the_confirm_step_shows_each_share_and_balance_after(self):
        self.client.force_login(self.bursar)
        response = review(self.client, [self.ada, self.bola], amount="40000", share_mode="equal")
        self.assertContains(response, "₦40,000 for 2 children")
        self.assertContains(response, "balance after ₦30,000", count=2)

    def test_one_transaction_and_a_receipt_per_child(self):
        response = self.save([self.ada, self.bola], amount="40000", share_mode="equal")
        txn = PaymentTransaction.all_objects.get(kind=TransactionKind.FAMILY)
        self.assertEqual(txn.shares().count(), 2)
        page = self.client.get(response["Location"])
        for payment in txn.shares():
            self.assertContains(page, reverse("payments:receipt", args=[payment.pk]))

    def test_it_is_the_familys_payment_when_the_school_has_families(self):
        SchoolModule.set_state(self.school, "families", True)
        self.save([self.ada, self.bola], amount="40000")
        self.assertEqual(PaymentTransaction.all_objects.get(kind="family").family, self.family)

    def test_it_works_without_the_families_module(self):
        SchoolModule.set_state(self.school, "families", False)
        self.save([self.ada, self.stranger], amount="40000")
        txn = PaymentTransaction.all_objects.get(kind="family")
        self.assertIsNone(txn.family)
        self.assertEqual(txn.shares().count(), 2)
        # Its pages open too.
        self.assertEqual(self.client.get(txn.get_absolute_url()).status_code, 200)
        self.assertEqual(
            self.client.get(reverse("payments:shared_receipt", args=[txn.pk])).status_code, 200
        )

    def test_children_who_are_not_one_family_share_no_family(self):
        SchoolModule.set_state(self.school, "families", True)
        self.save([self.ada, self.stranger], amount="40000")
        self.assertIsNone(PaymentTransaction.all_objects.get(kind="family").family)

    def test_saved_for_checking_is_one_pending_transaction(self):
        self.save([self.ada, self.bola], amount="40000", action="later")
        txn = PaymentTransaction.all_objects.get(kind="family")
        self.assertEqual(txn.status, PaymentStatus.PENDING)
        self.assertEqual(set(txn.shares().values_list("status", flat=True)), {"pending"})

    def test_an_owner_can_add_a_child_at_another_campus(self):
        self.save([self.ada, self.sade], user=self.owner, amount="40000")
        self.assertEqual(
            set(self.shares()), {self.ada.pk, self.sade.pk},
        )
        self.assertEqual(allocation.split_children([self.ada])[0].owed, D("30000"))

    def test_all_or_nothing(self):
        """A share refused as it is written leaves nothing behind."""
        self.client.force_login(self.bursar)
        response = review(self.client, [self.ada, self.bola], amount="40000")
        token = token_in(response)
        from unittest import mock

        with mock.patch.object(
            allocation, "allocate", side_effect=[mock.DEFAULT, allocation.AllocationError("No")],
            wraps=allocation.allocate,
        ):
            self.client.post(
                reverse("payments:record"), {"step": "save", "token": token, "action": "confirm"}
            )
        self.assertFalse(PaymentTransaction.all_objects.filter(kind="family").exists())
        self.assertFalse(Payment.all_objects.exists())

    def test_siblings_are_suggested_only_from_the_family(self):
        SchoolModule.set_state(self.school, "families", True)
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("payments:record_child"), {"student": self.ada.pk})
        names = {s["name"] for s in response.json()["siblings"]}
        # Same surname, no family link: never suggested.
        self.assertEqual(names, {"Bola Obi", "Chidi Obi"})
        page = self.client.get(reverse("payments:record") + f"?student={self.ada.pk}")
        self.assertContains(page, "Add Bola to this payment")

    def test_no_suggestions_without_the_families_module(self):
        SchoolModule.set_state(self.school, "families", False)
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("payments:record_child"), {"student": self.ada.pk})
        self.assertEqual(response.json()["siblings"], [])

    def test_a_family_in_the_url_picks_everyone_who_owes(self):
        SchoolModule.set_state(self.school, "families", True)
        self.client.force_login(self.bursar)
        response = self.client.get(reverse("payments:record") + f"?family={self.family.pk}")
        self.assertEqual(
            {s.pk for s in response.context["form"].students},
            {self.ada.pk, self.bola.pk, self.chidi.pk},  # Sade is at another campus
        )


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class SlipTests(RecordTestCase):
    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(settings.MEDIA_ROOT, ignore_errors=True)
        super().tearDownClass()

    def slip(self):
        return SimpleUploadedFile("slip.png", b"\x89PNG fake", content_type="image/png")

    def test_a_slip_is_kept_and_gated(self):
        self.client.force_login(self.bursar)
        response = record_payment(
            self.client, [self.ada], receipt=self.slip(), save_extra={"receipt_checked": "on"}
        )
        payment = Payment.all_objects.get()
        self.assertTrue(payment.receipt.name.startswith(f"receipts/{self.school.pk}/"))
        self.assertEqual(payment.status, PaymentStatus.CONFIRMED)
        self.assertEqual(response.status_code, 302)

    def test_confirming_with_a_slip_needs_the_check(self):
        self.client.force_login(self.bursar)
        response = record_payment(self.client, [self.ada], receipt=self.slip())
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Payment.all_objects.exists())

    def test_saving_a_slip_for_later_needs_no_check(self):
        self.client.force_login(self.bursar)
        record_payment(self.client, [self.ada], receipt=self.slip(), action="later")
        self.assertEqual(Payment.all_objects.get().status, PaymentStatus.PENDING)

    def test_a_family_payment_keeps_its_slip(self):
        self.client.force_login(self.bursar)
        record_payment(
            self.client, [self.ada, self.bola], amount="40000", receipt=self.slip(),
            save_extra={"receipt_checked": "on"},
        )
        self.assertTrue(PaymentTransaction.all_objects.get(kind="family").receipt)


class DuplicateTests(RecordTestCase):
    def existing(self, **extra):
        values = dict(
            branch=self.north, student=self.ada, term=self.n_term, amount=D("20000"),
            method="transfer", reference="FT-2612 0045",
        )
        values.update(extra)
        return Payment.all_objects.create(**values)

    def test_references_are_normalised(self):
        self.assertEqual(duplicates.normalise_reference(" ft-2612 0045 "), "FT26120045")

    def test_the_same_reference_is_caught(self):
        old = self.existing(student=self.bola, amount=D("5000"))
        self.client.force_login(self.bursar)
        response = review(self.client, [self.ada], method="transfer", reference="ft26120045")
        self.assertContains(response, "This looks like a payment already on SchoolCord")
        self.assertContains(response, "Bola Obi")
        self.assertEqual(response.context["duplicate"].transaction, old.transaction)

    def test_the_same_child_amount_and_near_date_is_caught(self):
        self.existing(
            reference="OTHER", date_paid=timezone.localdate() - timedelta(days=3), method="cash"
        )
        self.client.force_login(self.bursar)
        response = review(self.client, [self.ada], method="cash")
        self.assertIsNotNone(response.context["duplicate"])

    def test_four_days_apart_is_not(self):
        self.existing(reference="", date_paid=timezone.localdate() - timedelta(days=4))
        self.client.force_login(self.bursar)
        response = review(self.client, [self.ada])
        self.assertIsNone(response.context["duplicate"])

    def test_a_voided_payment_is_not(self):
        old = self.existing()
        old.void(reason="Wrong")
        self.client.force_login(self.bursar)
        response = review(self.client, [self.ada], method="transfer", reference="FT26120045")
        self.assertIsNone(response.context["duplicate"])

    def test_another_schools_payment_is_not(self):
        other = build_other_school()
        Payment.all_objects.create(
            branch=other.branch, student=other, amount=D("1000"), reference="FT26120045",
            term=Term.all_objects.get(branch=other.branch, is_current=True),
        )
        self.client.force_login(self.bursar)
        response = review(self.client, [self.ada], method="transfer", reference="FT26120045")
        self.assertIsNone(response.context["duplicate"])

    def test_a_shared_payments_reference_is_caught(self):
        txn = allocation.receive(
            amount=D("40000"), date_paid=timezone.localdate(), method="transfer",
            branch=self.north, reference="SHARED-1",
        )
        self.client.force_login(self.bursar)
        response = review(self.client, [self.ada], method="transfer", reference="shared 1")
        self.assertEqual(response.context["duplicate"].transaction, txn)

    def test_record_anyway_needs_a_reason(self):
        self.existing()
        self.client.force_login(self.bursar)
        response = record_payment(
            self.client, [self.ada], method="transfer", reference="FT26120045",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Payment.all_objects.count(), 1)

    def test_record_anyway_with_a_reason_is_saved_and_logged(self):
        self.existing()
        self.client.force_login(self.bursar)
        record_payment(
            self.client, [self.ada], method="transfer", reference="FT26120045",
            save_extra={"duplicate_reason": "Paid twice, parent confirmed"},
        )
        self.assertEqual(Payment.all_objects.count(), 2)
        event = AuditEvent.all_objects.get(action="payment.duplicate_recorded")
        self.assertEqual(event.changes["reason"][1], "Paid twice, parent confirmed")
        self.assertEqual(event.actor, self.bursar)

    def test_a_pending_parent_report_can_be_confirmed_instead(self):
        report = self.existing(
            status=PaymentStatus.PENDING, source=PaymentSource.PARENT, reference="CD-ABC1234",
        )
        self.client.force_login(self.bursar)
        response = review(self.client, [self.ada], method="transfer", reference="FT999")
        self.assertContains(response, "Confirm that report instead")
        response = self.client.post(reverse("payments:record"), {
            "step": "confirm_report", "token": token_in(response), "report": report.pk,
        })
        report.refresh_from_db()
        self.assertEqual(report.status, PaymentStatus.CONFIRMED)
        self.assertEqual(report.confirmed_by, self.bursar)
        self.assertEqual(Payment.all_objects.count(), 1)
        self.assertRedirects(response, reverse("payments:recorded", args=[report.pk]))

    def test_a_confirmed_payment_offers_no_confirm_instead(self):
        self.existing(source=PaymentSource.PARENT)
        self.client.force_login(self.bursar)
        response = review(self.client, [self.ada], method="transfer", reference="FT26120045")
        self.assertNotContains(response, "Confirm that report instead")

    def test_the_two_minute_guard_still_stands(self):
        self.client.force_login(self.bursar)
        record_payment(self.client, [self.ada])
        # The same press arriving again by another confirm step, reason given.
        record_payment(self.client, [self.ada], save_extra={"duplicate_reason": "x"})
        self.assertEqual(Payment.all_objects.count(), 1)


class OldAddressTests(RecordTestCase):
    def test_every_old_screen_leads_here_keeping_the_child(self):
        self.client.force_login(self.bursar)
        target = reverse("payments:record")
        for old in ("/payments/new/", "/payments/quick/", "/payments/family/record/"):
            response = self.client.get(f"{old}?student={self.ada.pk}&method=cash")
            self.assertEqual(response.status_code, 301, old)
            self.assertEqual(response["Location"], f"{target}?student={self.ada.pk}", old)

    def test_the_family_is_kept(self):
        self.client.force_login(self.bursar)
        response = self.client.get(f"/payments/family/record/?family={self.family.pk}")
        self.assertEqual(
            response["Location"], reverse("payments:record") + f"?family={self.family.pk}"
        )

    def test_nothing_to_keep(self):
        self.client.force_login(self.bursar)
        response = self.client.get("/payments/new/")
        self.assertEqual(response["Location"], reverse("payments:record"))

    def test_the_family_record_address_works_without_the_module(self):
        SchoolModule.set_state(self.school, "families", False)
        self.client.force_login(self.bursar)
        self.assertEqual(self.client.get("/payments/family/record/").status_code, 301)
