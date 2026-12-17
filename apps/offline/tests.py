import datetime as dt
import json
import uuid
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.academics.models import Class, Level
from apps.core.roles import Role
from apps.fees.models import FeeComponent, FeeStructure, StudentFeeAdjustment, Term, TermSequence
from apps.payments.models import Payment
from apps.schools.models import Branch, School, SchoolStatus
from apps.students.models import Sex, Student

from .models import ConflictKind, SyncAction, SyncConflict

PASSWORD = "offline-tests-not-real-77"
SYNC = "/offline/api/sync/"


def make_school(name="Bright Future Academy"):
    school = School.all_objects.create(name=name, status=SchoolStatus.ACTIVE)
    branch = Branch.all_objects.create(school=school, name="Main Campus")
    klass = Class.all_objects.create(branch=branch, name="JSS 1", stream="A",
                                     level=Level.JUNIOR_SECONDARY, year_in_level=1)
    term = Term.all_objects.create(branch=branch, name="First Term 2026/2027", academic_year="2026/2027",
                                   sequence=TermSequence.FIRST, is_current=True)
    structure = FeeStructure.all_objects.create(school_class=klass, term=term)
    FeeComponent.all_objects.create(fee_structure=structure, name="School Fees", amount=Decimal("50000"))
    student = Student.all_objects.create(
        branch=branch, school_class=klass, admission_number=f"{name[:2].upper()}/001",
        first_name="Ada", last_name="Obi", sex=Sex.FEMALE, parent_name="Mrs Obi", parent_phone="08034129876",
    )
    return school, branch, klass, term, student


def action(kind, data, *, id=None, created_at=None):
    return {"id": str(id or uuid.uuid4()), "kind": kind,
            "created_at": (created_at or timezone.now()).isoformat(), "data": data}


class SyncTestCase(TestCase):
    def setUp(self):
        self.school, self.branch, self.klass, self.term, self.student = make_school()
        User = get_user_model()
        self.owner = User.objects.create_user("owner", password=PASSWORD, role=Role.SCHOOL_OWNER, school=self.school)
        self.bursar = User.objects.create_user("bursar", password=PASSWORD, role=Role.BURSAR,
                                               school=self.school, branch=self.branch)
        self.principal = User.objects.create_user("principal", password=PASSWORD, role=Role.PRINCIPAL,
                                                  school=self.school, branch=self.branch)
        self.client.force_login(self.owner)

    def send(self, *actions, client=None, device="device-a"):
        response = (client or self.client).post(SYNC, json.dumps({"device": device, "actions": list(actions)}),
                                                content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["results"]

    def pay(self, amount="10000", **extra):
        return action("record_payment", {"student": str(self.student.pk), "amount": amount, "method": "cash",
                                         "date_paid": timezone.localdate().isoformat(), "label": "school_fees",
                                         "confirm": True, "term": str(self.term.pk), **extra})


class IdempotencyTests(SyncTestCase):
    def test_a_repeated_action_id_is_ignored(self):
        one = self.pay()
        first, = self.send(one)
        again, = self.send(one)
        self.assertEqual(first["status"], "applied")
        self.assertEqual(again["status"], "applied")
        self.assertTrue(again["repeat"])
        self.assertEqual(again["result"]["receipt_numbers"], first["result"]["receipt_numbers"])
        self.assertEqual(Payment.all_objects.count(), 1)
        self.assertEqual(SyncAction.all_objects.count(), 1)

    def test_the_same_student_is_not_added_twice(self):
        add = action("add_student", {"school_class": str(self.klass.pk), "admission_number": "BF/777",
                                     "first_name": "Tunde", "last_name": "Bakare", "sex": "male",
                                     "parent_name": "Mr Bakare", "parent_phone": "08031112222"})
        self.send(add)
        self.send(add)
        self.assertEqual(Student.all_objects.filter(admission_number="BF/777").count(), 1)

    def test_another_users_action_id_is_refused(self):
        one = self.pay()
        self.send(one)
        other = Client()
        other.force_login(self.bursar)
        result, = self.send(one, client=other)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(Payment.all_objects.count(), 1)


class ValidationTests(SyncTestCase):
    def test_invalid_actions_are_rejected_with_a_reason(self):
        cases = [
            (self.pay(amount="0"), "more than nothing"),
            (self.pay(method="transfer"), "reference"),
            (self.pay(date_paid=(timezone.localdate() + dt.timedelta(days=2)).isoformat()), "future"),
            (action("record_payment", {"student": "999999", "amount": "100", "method": "cash"}), "no longer"),
            (action("add_student", {"school_class": str(self.klass.pk), "first_name": "X"}), "required"),
            ({"id": "not-a-uuid", "kind": "record_payment", "data": {}}, "valid id"),
            (action("delete_everything", {}), "can't be saved"),
        ]
        for raw, words in cases:
            with self.subTest(words=words):
                result, = self.send(raw)
                self.assertEqual(result["status"], "rejected")
                self.assertIn(words, result["message"])
        self.assertEqual(Payment.all_objects.count(), 0)

    def test_a_refused_action_is_checked_again_on_retry(self):
        Term.all_objects.filter(pk=self.term.pk).update(is_current=False)
        raw = self.pay(term="")
        self.assertEqual(self.send(raw)[0]["status"], "rejected")
        Term.all_objects.filter(pk=self.term.pk).update(is_current=True)
        self.assertEqual(self.send(raw)[0]["status"], "applied")
        self.assertEqual(SyncAction.all_objects.get().attempts, 2)

    def test_one_refusal_does_not_stop_the_rest(self):
        results = self.send(self.pay(amount="0"), self.pay(amount="5000"))
        self.assertEqual([r["status"] for r in results], ["rejected", "applied"])


class PermissionTests(SyncTestCase):
    def test_roles_are_enforced(self):
        bursar = Client()
        bursar.force_login(self.bursar)
        add = action("add_student", {"school_class": str(self.klass.pk), "admission_number": "BF/9",
                                     "first_name": "A", "last_name": "B", "sex": "male",
                                     "parent_name": "P", "parent_phone": "08031112222"})
        result, = self.send(add, client=bursar)
        self.assertEqual(result["status"], "rejected")
        self.assertIn("role", result["message"])
        # A bursar may still take money.
        self.assertEqual(self.send(self.pay(), client=bursar)[0]["status"], "applied")

        principal = Client()
        principal.force_login(self.principal)
        klass = action("add_class", {"name": "JSS 2", "level": Level.JUNIOR_SECONDARY, "year_in_level": 2})
        self.assertEqual(self.send(klass, client=principal)[0]["status"], "rejected")

    def test_another_schools_student_is_not_found(self):
        _school, _branch, _klass, _term, theirs = make_school("Other College")
        result, = self.send(self.pay(student=str(theirs.pk)))
        self.assertEqual(result["status"], "rejected")
        self.assertFalse(Payment.all_objects.filter(student=theirs).exists())

    def test_another_campus_is_out_of_reach_for_campus_staff(self):
        other = Branch.all_objects.create(school=self.school, name="Annex")
        klass = Class.all_objects.create(branch=other, name="JSS 1", level=Level.JUNIOR_SECONDARY, year_in_level=1)
        Term.all_objects.create(branch=other, name="First Term", academic_year="2026/2027",
                                sequence=TermSequence.FIRST, is_current=True)
        child = Student.all_objects.create(branch=other, school_class=klass, admission_number="AN/1",
                                           first_name="B", last_name="C", sex=Sex.MALE,
                                           parent_name="P", parent_phone="08031112222")
        bursar = Client()
        bursar.force_login(self.bursar)
        result, = self.send(self.pay(student=str(child.pk), term=""), client=bursar)
        self.assertEqual(result["status"], "rejected")

    def test_signed_out_and_non_staff_are_refused(self):
        anonymous = Client()
        self.assertEqual(anonymous.post(SYNC, "{}", content_type="application/json").status_code, 401)
        platform = Client()
        platform.force_login(get_user_model().objects.create_user("plat", password=PASSWORD, role=Role.PLATFORM_OWNER))
        self.assertEqual(platform.post(SYNC, "{}", content_type="application/json").status_code, 403)

    def test_csrf_is_required(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.owner)
        response = strict.post(SYNC, json.dumps({"actions": [self.pay()]}), content_type="application/json")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Payment.all_objects.count(), 0)


class ReceiptNumberTests(SyncTestCase):
    def test_receipt_numbers_are_assigned_in_order(self):
        results = self.send(self.pay("1000"), self.pay("2000"), self.pay("3000"))
        numbers = [r["result"]["receipt_numbers"][0] for r in results]
        self.assertEqual(numbers, sorted(numbers))
        self.assertEqual(len(set(numbers)), 3)
        self.assertTrue(all(n.startswith("RCP-") for n in numbers))
        amounts = [str(Payment.all_objects.get(pk=r["result"]["payment_ids"][0]).amount) for r in results]
        self.assertEqual(amounts, ["1000.00", "2000.00", "3000.00"])

    def test_two_devices_paying_for_one_child_both_land(self):
        bursar = Client()
        bursar.force_login(self.bursar)
        self.send(self.pay("7000"), device="phone")
        self.send(self.pay("8000"), client=bursar, device="laptop")
        self.assertEqual(sorted(str(p.amount) for p in Payment.all_objects.filter(student=self.student)),
                         ["7000.00", "8000.00"])

    def test_a_payment_for_a_student_added_offline(self):
        add_id = uuid.uuid4()
        add = action("add_student", {"school_class": str(self.klass.pk), "admission_number": "BF/500",
                                     "first_name": "Chidi", "last_name": "Eze", "sex": "male",
                                     "parent_name": "Mrs Eze", "parent_phone": "08035556666"}, id=add_id)
        pay = self.pay(student=f"local:{add_id}")
        added, paid = self.send(add, pay)
        self.assertEqual((added["status"], paid["status"]), ("applied", "applied"))
        self.assertTrue(Payment.all_objects.filter(student_id=added["result"]["id"]).exists())

    def test_a_payment_whose_student_failed_is_held(self):
        result, = self.send(self.pay(student=f"local:{uuid.uuid4()}"))
        self.assertEqual(result["status"], "rejected")
        self.assertIn("hasn't reached the server", result["message"])


class ConflictTests(SyncTestCase):
    def edit(self, changes, base, when):
        return action("edit_student", {"id": str(self.student.pk), "changes": changes, "base": base}, created_at=when)

    def test_untouched_fields_take_the_offline_value(self):
        result, = self.send(self.edit({"parent_name": "Mrs Ada Obi"}, {"parent_name": "Mrs Obi"}, timezone.now()))
        self.assertEqual(result["status"], "applied")
        self.student.refresh_from_db()
        self.assertEqual(self.student.parent_name, "Mrs Ada Obi")
        self.assertFalse(SyncConflict.all_objects.exists())

    def test_an_older_offline_edit_loses_and_is_flagged(self):
        earlier = timezone.now() - dt.timedelta(hours=1)
        self.student.parent_phone = "08030000001"
        self.student.save()  # someone online changes it after the device's edit
        result, = self.send(self.edit({"parent_phone": "08039999999"}, {"parent_phone": "08034129876"}, earlier))
        self.assertEqual(result["status"], "applied")
        self.student.refresh_from_db()
        self.assertEqual(self.student.parent_phone, "08030000001")
        conflict = SyncConflict.all_objects.get()
        self.assertEqual((conflict.kind, conflict.kept, conflict.field), (ConflictKind.FIELD, "server", "parent_phone"))
        self.assertEqual(conflict.offline_value, "08039999999")

    def test_a_later_offline_edit_wins_and_is_flagged(self):
        self.student.parent_phone = "08030000001"
        self.student.save()
        later = timezone.now() + dt.timedelta(seconds=1)
        self.send(self.edit({"parent_phone": "08039999999"}, {"parent_phone": "08034129876"}, later))
        self.student.refresh_from_db()
        self.assertEqual(self.student.parent_phone, "08039999999")
        conflict = SyncConflict.all_objects.get()
        self.assertEqual((conflict.kept, conflict.server_value), ("offline", "08030000001"))

    def test_an_edit_to_a_deleted_record_is_a_conflict(self):
        pk = self.student.pk
        Student.all_objects.filter(pk=pk).delete()
        result, = self.send(self.edit({"first_name": "Ada"}, {}, timezone.now()))
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(SyncConflict.all_objects.get().kind, ConflictKind.GONE)

    def test_a_moved_term_wins_over_an_offline_payment(self):
        Term.all_objects.filter(pk=self.term.pk).update(is_current=False)
        new_term = Term.all_objects.create(branch=self.branch, name="Second Term 2026/2027", academic_year="2026/2027",
                                           sequence=TermSequence.SECOND, is_current=True)
        raw = self.pay()
        result, = self.send(raw)
        self.assertEqual(result["status"], "rejected")
        self.assertIn("Second Term", result["message"])
        self.assertEqual(SyncConflict.all_objects.get().kind, ConflictKind.TERM_CHANGED)
        raw["data"]["allow_term_change"] = True
        self.assertEqual(self.send(raw)[0]["status"], "applied")
        self.assertEqual(Payment.all_objects.get().term, new_term)
        self.assertEqual(SyncConflict.all_objects.count(), 1)  # reported once

    def test_a_closed_term_refuses_a_discount(self):
        Term.all_objects.filter(pk=self.term.pk).update(is_current=False)
        Term.all_objects.create(branch=self.branch, name="Second Term", academic_year="2026/2027",
                                sequence=TermSequence.SECOND, is_current=True)
        result, = self.send(action("add_adjustment", {"student": str(self.student.pk), "term": str(self.term.pk),
                                                      "kind": "discount", "amount": "5000", "description": "Sibling"}))
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(SyncConflict.all_objects.get().kind, ConflictKind.TERM_CLOSED)
        self.assertFalse(StudentFeeAdjustment.all_objects.exists())

    def test_a_discount_in_the_current_term(self):
        result, = self.send(action("add_adjustment", {"student": str(self.student.pk), "kind": "discount",
                                                      "amount": "5000", "description": "Sibling discount"}))
        self.assertEqual(result["status"], "applied")
        adjustment = StudentFeeAdjustment.all_objects.get()
        self.assertEqual((adjustment.term, adjustment.created_by), (self.term, self.owner))

    def test_class_add_and_edit(self):
        added, = self.send(action("add_class", {"name": "JSS 2", "level": Level.JUNIOR_SECONDARY,
                                                "year_in_level": 2, "stream": "B"}))
        self.assertEqual(added["status"], "applied")
        edited, = self.send(action("edit_class", {"id": str(added["result"]["id"]),
                                                  "changes": {"stream": "C"}, "base": {"stream": "B"}}))
        self.assertEqual(edited["status"], "applied")
        self.assertEqual(Class.all_objects.get(pk=added["result"]["id"]).stream, "C")

    def test_conflict_review_page(self):
        self.student.parent_phone = "08030000001"
        self.student.save()
        self.send(self.edit({"parent_phone": "08039999999"}, {"parent_phone": "08034129876"},
                            timezone.now() - dt.timedelta(hours=1)))
        page = self.client.get(reverse("offline:conflicts"))
        self.assertContains(page, "Edited in two places")
        conflict = SyncConflict.all_objects.get()
        self.client.post(reverse("offline:conflicts"), {"conflict": conflict.pk})
        conflict.refresh_from_db()
        self.assertEqual(conflict.reviewed_by, self.owner)
        bursar = Client()
        bursar.force_login(self.bursar)
        self.assertEqual(bursar.get(reverse("offline:conflicts")).status_code, 403)


class SnapshotTests(SyncTestCase):
    url = "/offline/api/snapshot/"

    def test_owner_gets_the_school(self):
        data = self.client.get(self.url).json()
        self.assertEqual(data["school"]["name"], "Bright Future Academy")
        self.assertEqual([s["full_name"] for s in data["students"]], ["Ada Obi"])
        self.assertEqual(data["students"][0]["balance"]["owed"], "50000.00")
        self.assertEqual(data["report"]["expected"], "50000.00")
        self.assertTrue(data["can"]["add_class"])
        self.assertEqual(data["policy"], {"session_days": 14, "lock_minutes": 5, "pin_attempts": 5})

    def test_only_this_school(self):
        make_school("Other College")
        names = [s["full_name"] for s in self.client.get(self.url).json()["students"]]
        self.assertEqual(names, ["Ada Obi"])

    def test_capabilities_follow_the_role(self):
        bursar = Client()
        bursar.force_login(self.bursar)
        can = bursar.get(self.url).json()["can"]
        self.assertTrue(can["record_payment"])
        self.assertFalse(can["add_student"])
        self.assertFalse(can["add_class"])

    def test_nothing_secret_is_included(self):
        School.all_objects.filter(pk=self.school.pk).update(bank_account_number="0123456789")
        body = self.client.get(self.url).content.decode()
        self.assertNotIn("0123456789", body)
        self.assertNotIn("password", body.lower())

    def test_never_cached_and_signed_out_refused(self):
        self.assertEqual(self.client.get(self.url)["Cache-Control"], "no-store")
        self.assertEqual(Client().get(self.url).status_code, 401)

    @override_settings(OFFLINE_SESSION_DAYS=3)
    def test_policy_from_settings(self):
        self.assertEqual(self.client.get(self.url).json()["policy"]["session_days"], 3)


class OfficeShellTests(SyncTestCase):
    def test_the_shell_holds_no_data(self):
        page = self.client.get("/office/")
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Ada")
        self.assertNotContains(page, "Bright Future")
        self.assertNotContains(page, "owner")
        self.assertEqual(page["Cache-Control"], "no-cache")

    @override_settings(OFFLINE_ENABLED=False)
    def test_switched_off(self):
        self.assertEqual(self.client.get("/office/").status_code, 404)


class ConflictCountTests(SyncTestCase):
    def test_admins_see_how_many_to_check(self):
        SyncConflict.all_objects.create(school=self.school, kind=ConflictKind.FIELD, target_type="students.Student",
                                        target_id=str(self.student.pk), message="x")
        self.assertEqual(self.client.get("/offline/api/snapshot/").json()["conflicts_to_check"], 1)
        bursar = Client()
        bursar.force_login(self.bursar)
        self.assertIsNone(bursar.get("/offline/api/snapshot/").json()["conflicts_to_check"])
