"""The school directory: importing it, and that it never becomes a pay route."""

from __future__ import annotations

import tempfile
from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.test import TestCase
from django.urls import NoReverseMatch, reverse

from apps.accounts.models import User
from apps.core.roles import Role
from apps.parents import services as parent_services
from apps.parents import urls as parent_urls
from apps.schools.models import School

from . import services
from .models import DirectoryInterest, DirectorySchool

CSV = """name,town,state,phone,email,head teacher
Bright Future School,Warri,Delta,08031234567,head@bright.example,Mrs A. Okoro
bright  future school,Sapele,DELTA,08000000000,,
Bright Future School,Ikeja,Lagos,,,
,Warri,Delta,,,
Morning Star Academy,Ughelli,Delta,08099990000,info@star.example,Mr B
"""


class ImportDirectoryTests(TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "schools.csv"
        self.path.write_text(CSV)

    def tearDown(self):
        self.dir.cleanup()

    def run_import(self, *extra):
        out = StringIO()
        call_command("import_directory", str(self.path), "--source", "State list",
                     "--source-date", "2026-11-01", *extra, stdout=out)
        return out.getvalue()

    def test_a_dry_run_saves_nothing(self):
        output = self.run_import()
        self.assertIn("3 to add", output)
        self.assertIn("Dry run", output)
        self.assertFalse(DirectorySchool.objects.exists())

    def test_commit_dedupes_on_name_and_state(self):
        output = self.run_import("--commit")
        self.assertIn("1 already listed or repeated", output)
        self.assertEqual(
            sorted(DirectorySchool.objects.values_list("name", "state")),
            [("Bright Future School", "Delta"), ("Bright Future School", "Lagos"),
             ("Morning Star Academy", "Delta")],
        )
        row = DirectorySchool.objects.get(name="Morning Star Academy")
        self.assertEqual(row.source, "State list")
        self.assertEqual(str(row.source_date), "2026-11-01")
        self.assertIsNone(row.school)
        # Running again adds nothing.
        self.assertIn("0 to add", self.run_import("--commit"))
        self.assertEqual(DirectorySchool.objects.count(), 3)

    def test_contact_columns_are_ignored(self):
        output = self.run_import("--commit")
        self.assertIn("Ignored columns: email, head teacher, phone", output)
        field_names = {f.name for f in DirectorySchool._meta.get_fields()}
        self.assertFalse(field_names & {"phone", "email", "contact", "contact_email", "contact_phone"})
        stored = " ".join(
            str(v) for row in DirectorySchool.objects.values() for v in row.values()
        )
        for detail in ("0803", "0809", "0800", "@", "Okoro"):
            self.assertNotIn(detail, stored)


class DirectoryIsNeverPayableTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.entry = DirectorySchool.objects.create(
            name="Morning Star Academy", slug="morning-star-academy", town="Ughelli", state="Delta"
        )

    def test_school_by_slug_returns_none_for_a_directory_school(self):
        self.assertIsNone(parent_services.school_by_slug(self.entry.slug))

    def test_the_only_directory_route_is_ask_to_join(self):
        directory_routes = [
            p.name for p in parent_urls.urlpatterns if str(p.pattern).startswith("directory/")
        ]
        self.assertEqual(directory_routes, ["ask_to_join"])
        with self.assertRaises(NoReverseMatch):
            reverse("parents:directory_pay", args=[self.entry.slug])
        # The pay screens look the slug up as a School, and find nothing.
        self.assertIsNone(parent_services.school_by_slug(self.entry.slug))

    def test_search_hides_linked_schools(self):
        self.assertEqual(services.search("morning"), [self.entry])
        self.entry.school = School.all_objects.create(name="Morning Star Academy")
        self.entry.save()
        self.assertEqual(services.search("morning"), [])

    def test_the_directory_shows_without_a_query(self):
        self.assertEqual(services.search(""), [self.entry])


class InterestCountTests(TestCase):
    def test_the_platform_owner_sees_the_counts(self):
        entry = DirectorySchool.objects.create(name="Morning Star Academy", slug="msa", state="Delta")
        quiet = DirectorySchool.objects.create(name="Quiet School", slug="quiet", state="Delta")
        DirectoryInterest.objects.create(school=entry)
        DirectoryInterest.objects.create(school=entry)
        platform = User.objects.create_user("platform", password="pw", role=Role.PLATFORM_OWNER)
        self.client.force_login(platform)
        response = self.client.get(reverse("leads:platform"))
        self.assertEqual(response.context["join_total"], 2)
        self.assertEqual([(r.name, r.asks) for r in response.context["join_rows"]],
                         [("Morning Star Academy", 2)])
        self.assertNotIn(quiet, response.context["join_rows"])
        self.assertContains(response, "Schools parents asked to join")
