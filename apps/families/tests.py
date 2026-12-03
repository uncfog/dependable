"""Grouping children into a family, without touching any child's own record."""

from __future__ import annotations

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.core.permissions import Capability, capabilities_for
from apps.core.roles import Role
from apps.core.tenancy import scope_to
from apps.payments import allocation
from apps.payments.models import Payment
from apps.payments.tests_allocation import build_other_school, build_school
from apps.schools.models import School, SchoolModule
from apps.students import fees
from apps.students.models import Student

from .balances import summary_for
from .models import Family, FamilyMembership
from .services import FamilyLinkError, link, unlink

User = get_user_model()
D = Decimal


class FamilyTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        for key, value in build_school().items():
            setattr(cls, key, value)
        SchoolModule.all_objects.create(school=cls.school, key="families", enabled=True)


class ModelTests(FamilyTestCase):
    def test_one_active_family_per_child(self):
        other = Family.all_objects.create(school=self.school, name="Another")

        with self.assertRaises(FamilyLinkError):
            link(other, self.ada, by=self.owner)

    def test_the_database_holds_that_too(self):
        other = Family.all_objects.create(school=self.school, name="Another")

        with self.assertRaises(IntegrityError), transaction.atomic():
            FamilyMembership.all_objects.create(family=other, student=self.ada)

    def test_a_family_code_is_unique_per_school_whatever_its_case(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Family.all_objects.create(school=self.school, name="Copy", family_code="f-1")

    def test_two_schools_can_use_the_same_code(self):
        other = School.all_objects.create(name="Bravo")

        Family.all_objects.create(school=other, name="Theirs", family_code="F-1")

    def test_many_families_can_have_no_code(self):
        Family.all_objects.create(school=self.school, name="One")
        Family.all_objects.create(school=self.school, name="Two")

    def test_a_child_from_another_school_cannot_join(self):
        with self.assertRaises(FamilyLinkError):
            link(self.family, build_other_school(), by=self.owner)

    def test_leaving_keeps_the_history_and_allows_a_new_family(self):
        membership = FamilyMembership.all_objects.get(student=self.ada, ended_at__isnull=True)
        unlink(membership, by=self.owner)

        membership.refresh_from_db()
        self.assertIsNotNone(membership.ended_at)
        self.assertEqual(membership.ended_by, self.owner)
        other = Family.all_objects.create(school=self.school, name="Another")
        link(other, self.ada, by=self.owner)
        self.assertEqual(FamilyMembership.all_objects.filter(student=self.ada).count(), 2)

    def test_leaving_does_not_change_any_money(self):
        txn = allocation.receive(
            amount=D("50000"), date_paid=timezone.localdate(), method="cash",
            actor=self.bursar, branch=self.north, family=self.family,
        )
        allocation.allocate(txn, self.ada, D("50000"), actor=self.bursar)

        unlink(
            FamilyMembership.all_objects.get(student=self.ada, ended_at__isnull=True),
            by=self.owner,
        )

        self.assertEqual(Payment.all_objects.get().student, self.ada)
        self.assertEqual(
            fees.position_for(Student.all_objects.get(pk=self.ada.pk)).total_owed, D("0")
        )

    def test_linking_is_recorded(self):
        self.assertTrue(
            AuditEvent.all_objects.filter(action="familymembership.created").exists()
        )

    def test_nothing_is_merged_or_changed_on_the_child(self):
        before = Student.all_objects.filter(pk=self.ada.pk).values().get()

        other = Family.all_objects.create(school=self.school, name="Another")
        unlink(
            FamilyMembership.all_objects.get(student=self.ada, ended_at__isnull=True),
            by=self.owner,
        )
        link(other, self.ada, by=self.owner)

        self.assertEqual(Student.all_objects.filter(pk=self.ada.pk).values().get(), before)

    def test_no_family_is_made_for_children_who_just_share_a_surname(self):
        """Every child here is an Obi, and the stranger stays out."""
        self.assertFalse(
            FamilyMembership.all_objects.filter(student=self.stranger).exists()
        )


class SummaryTests(FamilyTestCase):
    def summary(self, user):
        with scope_to(school_id=user.school_id, branch_id=user.branch_id, role=user.role):
            return summary_for(self.family)

    def test_the_family_total_adds_up_each_childs_balance(self):
        Payment.all_objects.create(
            branch=self.north, student=self.ada, term=self.n_term, amount=D("20000")
        )

        summary = self.summary(self.owner)

        self.assertEqual(len(summary.children), 4)
        self.assertEqual(summary.total_owed, D("30000") + D("50000") * 3)
        self.assertFalse(summary.has_children_elsewhere)

    def test_one_childs_credit_does_not_reduce_a_siblings_debt(self):
        Payment.all_objects.create(
            branch=self.north, student=self.ada, term=self.n_term, amount=D("70000")
        )

        summary = self.summary(self.owner)

        self.assertEqual(summary.total_owed, D("150000"))
        self.assertEqual(summary.total_credit, D("20000"))

    def test_money_not_yet_shared_out_is_beside_the_total_not_inside_it(self):
        allocation.receive(
            amount=D("10000"), date_paid=timezone.localdate(), method="cash",
            actor=self.bursar, branch=self.north, family=self.family,
        )

        summary = self.summary(self.owner)

        self.assertEqual(summary.unallocated, D("10000"))
        self.assertEqual(summary.total_owed, D("200000"))

    def test_campus_staff_see_their_own_children_and_a_note_about_the_rest(self):
        summary = self.summary(self.bursar)

        self.assertEqual(
            {row.student.first_name for row in summary.children}, {"Ada", "Bola", "Chidi"}
        )
        self.assertTrue(summary.has_children_elsewhere)
        self.assertEqual(summary.total_owed, D("150000"))

    def test_a_child_who_left_is_not_counted(self):
        unlink(
            FamilyMembership.all_objects.get(student=self.ada, ended_at__isnull=True),
            by=self.owner,
        )

        self.assertEqual(self.summary(self.owner).total_owed, D("150000"))


class ScreenTests(FamilyTestCase):
    def test_campus_staff_are_told_about_children_elsewhere_without_details(self):
        self.client.force_login(self.bursar)

        response = self.client.get(reverse("families:detail", args=[self.family.pk]))

        self.assertContains(response, "children at another campus")
        self.assertNotContains(response, "Sade")

    def test_the_owner_sees_everyone(self):
        self.client.force_login(self.owner)

        self.assertContains(
            self.client.get(reverse("families:detail", args=[self.family.pk])), "Sade"
        )

    def test_families_takes_outstandings_place_on_the_phone_home(self):
        self.client.force_login(self.bursar)

        response = self.client.get(reverse("core:bursar_dashboard"))

        labels = [tile["label"] for tile in response.context["phone_actions"]]
        self.assertIn("Families", labels)
        self.assertNotIn("Outstanding", labels)
        services = [tile["label"] for tile in response.context["phone_services"]]
        self.assertNotIn("Families", services)

    def test_the_profile_is_a_hub_like_the_students(self):
        self.client.force_login(self.owner)

        response = self.client.get(reverse("families:detail", args=[self.family.pk]))

        self.assertContains(response, 'aria-label="For this family"')
        self.assertContains(response, 'class="hero-card"')
        self.assertContains(response, "Owed by these children")
        self.assertContains(
            response, f'{reverse("payments:shared_record")}?family={self.family.pk}'
        )
        self.assertContains(response, reverse("families:update", args=[self.family.pk]))
        self.assertContains(response, "Payment history")
        self.assertContains(response, f'href="{reverse("families:list")}"')

    def test_the_hub_offers_no_editing_or_recording_to_a_reader(self):
        # A bursar records payments but does not manage families.
        self.client.force_login(self.bursar)

        response = self.client.get(reverse("families:detail", args=[self.family.pk]))

        self.assertContains(response, "Record family payment")
        self.assertNotContains(response, reverse("families:update", args=[self.family.pk]))
        self.assertNotContains(response, "from this family")

    def test_the_history_lists_family_payments_and_each_childs_own(self):
        shared_txn = allocation.receive(
            amount=D("10000"), date_paid=timezone.localdate(), method="cash",
            actor=self.bursar, branch=self.north, family=self.family,
        )
        own = Payment.all_objects.create(
            branch=self.north, student=self.ada, term=self.n_term, amount=D("20000")
        )
        self.client.force_login(self.owner)

        response = self.client.get(reverse("families:detail", args=[self.family.pk]))

        urls = [row.url for row in response.context["history"]]
        self.assertIn(shared_txn.get_absolute_url(), urls)
        self.assertIn(own.get_absolute_url(), urls)
        self.assertContains(response, f"Receipt {own.receipt_number}")
        self.assertContains(response, "not yet allocated")
        self.assertEqual(response.context["paid_total"], D("20000"))

    def test_the_list_finds_by_name_or_code(self):
        self.client.force_login(self.bursar)
        url = reverse("families:list")

        self.assertContains(self.client.get(url, {"q": "obis"}), "The Obis")
        self.assertContains(self.client.get(url, {"q": "F-1"}), "The Obis")
        self.assertNotContains(self.client.get(url, {"q": "nobody"}), "The Obis")

    def test_the_owner_and_principal_can_create_one(self):
        second = Student.all_objects.create(
            branch=self.stranger.branch, school_class=self.stranger.school_class,
            admission_number="A8", first_name="Second", last_name="Child",
            sex=self.stranger.sex, parent_name="P", parent_phone="08030000000",
        )
        for user, name, child in ((self.owner, "Family A", self.stranger),
                                  (self.principal, "Family B", second)):
            self.client.force_login(user)
            response = self.client.post(
                reverse("families:create"),
                {"name": name, "family_code": "", "child": [child.pk]},
            )
            self.assertEqual(response.status_code, 302)
            self.assertEqual(Family.all_objects.get(name=name).school, self.school)

    def test_a_repeated_code_is_an_error_not_a_crash(self):
        self.client.force_login(self.owner)

        response = self.client.post(
            reverse("families:create"),
            {"name": "Copy", "family_code": "f-1", "child": [self.stranger.pk]},
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Family.all_objects.filter(name="Copy").exists())

    def test_a_bursar_can_read_but_not_change(self):
        self.client.force_login(self.bursar)

        self.assertEqual(self.client.get(reverse("families:list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("families:create")).status_code, 403)
        self.assertEqual(
            self.client.post(
                reverse("families:add_child", args=[self.family.pk]), {"student": "A9"}
            ).status_code,
            403,
        )

    def test_adding_a_child_by_their_number(self):
        self.client.force_login(self.principal)

        response = self.client.post(
            reverse("families:add_child", args=[self.family.pk]), {"student": "A9"}
        )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            FamilyMembership.all_objects.filter(
                family=self.family, student=self.stranger, ended_at__isnull=True
            ).exists()
        )

    def test_a_child_already_in_a_family_is_refused_with_a_reason(self):
        other = Family.all_objects.create(school=self.school, name="Another")
        self.client.force_login(self.owner)

        response = self.client.post(
            reverse("families:add_child", args=[other.pk]), {"student": "A1"}, follow=True
        )

        self.assertContains(response, "already")
        self.assertFalse(FamilyMembership.all_objects.filter(family=other).exists())

    def test_a_principal_cannot_add_a_child_from_another_campus(self):
        self.client.force_login(self.principal)
        membership = FamilyMembership.all_objects.get(student=self.ada, ended_at__isnull=True)
        unlink(membership, by=self.owner)
        FamilyMembership.all_objects.filter(student=self.sade).update(ended_at=timezone.now())

        self.client.post(
            reverse("families:add_child", args=[self.family.pk]), {"student": "S1"}
        )

        self.assertFalse(
            FamilyMembership.all_objects.filter(student=self.sade, ended_at__isnull=True).exists()
        )

    def test_removing_a_child_is_post_only_and_keeps_the_record(self):
        membership = FamilyMembership.all_objects.get(student=self.ada, ended_at__isnull=True)
        url = reverse("families:remove_child", args=[membership.pk])
        self.client.force_login(self.owner)

        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.client.post(url).status_code, 302)
        membership.refresh_from_db()
        self.assertIsNotNone(membership.ended_at)

    def test_another_schools_family_is_a_404(self):
        other = School.all_objects.create(name="Bravo")
        SchoolModule.all_objects.create(school=other, key="families", enabled=True)
        stranger = User.objects.create_user(
            "stranger", password="pw", role=Role.SCHOOL_OWNER, school=other
        )
        self.client.force_login(stranger)

        self.assertEqual(
            self.client.get(reverse("families:detail", args=[self.family.pk])).status_code, 404
        )

    def test_the_childs_page_links_to_their_family(self):
        self.client.force_login(self.bursar)

        response = self.client.get(reverse("students:student_detail", args=[self.ada.pk]))

        self.assertContains(response, reverse("families:detail", args=[self.family.pk]))


class ModuleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for key, value in build_school().items():
            setattr(cls, key, value)

    def test_it_is_off_until_a_school_is_given_it(self):
        self.client.force_login(self.owner)

        self.assertEqual(self.client.get(reverse("families:list")).status_code, 403)

    def test_the_sidebar_and_childs_page_do_not_offer_it_while_off(self):
        self.client.force_login(self.owner)

        response = self.client.get(reverse("students:student_detail", args=[self.ada.pk]))

        self.assertNotContains(response, reverse("families:list"))

    def test_switching_on_opens_it(self):
        SchoolModule.all_objects.create(school=self.school, key="families", enabled=True)
        self.client.force_login(self.owner)

        self.assertEqual(self.client.get(reverse("families:list")).status_code, 200)


class CapabilityTests(TestCase):
    def test_who_holds_what(self):
        for role, view, manage in (
            (Role.PLATFORM_OWNER, True, True),
            (Role.SCHOOL_OWNER, True, True),
            (Role.PRINCIPAL, True, True),
            (Role.BURSAR, True, False),
        ):
            held = capabilities_for(role)
            self.assertEqual(Capability.VIEW_FAMILIES in held, view, role)
            self.assertEqual(Capability.MANAGE_FAMILIES in held, manage, role)


class FamilyBySearchTests(FamilyTestCase):
    """New family: find the children by name, add them, then create."""

    def kid(self, number, first, last, branch_tag="n", phone="08039990000"):
        klass = getattr(self, f"{branch_tag}_class")
        return Student.all_objects.create(
            branch=klass.branch, school_class=klass, admission_number=number,
            first_name=first, last_name=last, sex=self.ada.sex,
            parent_name=f"Mrs {last}", parent_phone=phone,
            parent_email=f"{last.lower()}@example.test",
        )

    def setUp(self):
        self.tobi = self.kid("N10", "Tobi", "Okonkwo")
        self.tola = self.kid("N11", "Tola", "Okonkwo")
        self.south_kid = self.kid("S10", "Sola", "Okonkwo", branch_tag="s")
        self.search_url = reverse("families:student_search")

    def test_search_finds_by_name_and_says_who_is_taken(self):
        self.client.force_login(self.owner)
        results = self.client.get(self.search_url, {"q": "okonkwo"}).json()["results"]
        self.assertEqual({r["name"] for r in results},
                         {"Tobi Okonkwo", "Tola Okonkwo", "Sola Okonkwo"})
        self.assertTrue(all(r["campus"] for r in results))
        ada = self.client.get(self.search_url, {"q": "ada obi"}).json()["results"][0]
        self.assertEqual(ada["family"]["name"], "The Obis")

    def test_a_principal_only_finds_their_own_campus(self):
        self.client.force_login(self.principal)
        results = self.client.get(self.search_url, {"q": "okonkwo"}).json()["results"]
        self.assertEqual({r["name"] for r in results}, {"Tobi Okonkwo", "Tola Okonkwo"})
        self.assertFalse(any(r["campus"] for r in results))

    def test_search_needs_two_letters_and_family_rights(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(self.search_url, {"q": "o"}).json()["results"], [])
        self.client.force_login(self.bursar)
        self.assertEqual(self.client.get(self.search_url, {"q": "okonkwo"}).status_code, 403)

    def test_creating_with_several_children_links_them_all(self):
        self.client.force_login(self.principal)
        response = self.client.post(reverse("families:create"), {
            "name": "The Okonkwo family", "contact_phone": "08039990000",
            "child": [self.tobi.pk, self.tola.pk],
        })
        family = Family.all_objects.get(name="The Okonkwo family")
        self.assertRedirects(response, family.get_absolute_url(), fetch_redirect_response=False)
        self.assertEqual(
            set(FamilyMembership.all_objects.filter(family=family, ended_at__isnull=True)
                .values_list("student_id", flat=True)),
            {self.tobi.pk, self.tola.pk},
        )

    def test_no_children_means_no_family(self):
        self.client.force_login(self.owner)
        response = self.client.post(reverse("families:create"), {"name": "Empty"})
        self.assertContains(response, "Add at least one child")
        self.assertFalse(Family.all_objects.filter(name="Empty").exists())

    def test_a_child_already_in_a_family_stops_the_whole_thing(self):
        self.client.force_login(self.owner)
        response = self.client.post(reverse("families:create"), {
            "name": "Mixed", "child": [self.tobi.pk, self.ada.pk],
        })
        self.assertContains(response, "Ada Obi is already in The Obis")
        self.assertFalse(Family.all_objects.filter(name="Mixed").exists())
        self.assertFalse(FamilyMembership.all_objects.filter(student=self.tobi).exists())

    def test_a_principal_cannot_add_another_campus_by_id(self):
        self.client.force_login(self.principal)
        self.client.post(reverse("families:create"), {
            "name": "Reach", "child": [self.tobi.pk, self.south_kid.pk],
        })
        family = Family.all_objects.get(name="Reach")
        self.assertEqual(
            list(FamilyMembership.all_objects.filter(family=family).values_list("student_id", flat=True)),
            [self.tobi.pk],
        )

    def test_without_javascript_adding_fills_the_details_from_the_first_child(self):
        self.client.force_login(self.principal)
        page = self.client.get(reverse("families:create"), {"q": "tobi", "add": self.tobi.pk})
        self.assertContains(page, 'name="child" value="%d"' % self.tobi.pk)
        self.assertEqual(page.context["form"].initial["name"], "The Okonkwo family")
        self.assertEqual(page.context["form"].initial["contact_phone"], "08039990000")
        removed = self.client.get(reverse("families:create"),
                                  {"child": [self.tobi.pk], "remove": self.tobi.pk})
        self.assertEqual(removed.context["chosen"], [])

    def test_the_family_page_adds_a_child_found_by_search(self):
        self.client.force_login(self.principal)
        detail = self.client.get(reverse("families:detail", args=[self.family.pk]))
        self.assertContains(detail, "data-child-adder")
        self.client.post(reverse("families:add_child", args=[self.family.pk]),
                         {"child": self.tobi.pk})
        self.assertTrue(FamilyMembership.all_objects.filter(
            family=self.family, student=self.tobi, ended_at__isnull=True).exists())

    def test_the_family_page_cannot_reach_another_campus_by_id(self):
        self.client.force_login(self.principal)
        self.client.post(reverse("families:add_child", args=[self.family.pk]),
                         {"child": self.south_kid.pk})
        self.assertFalse(FamilyMembership.all_objects.filter(student=self.south_kid).exists())
