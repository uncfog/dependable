"""The three ways in: Excel or CSV, Snap your notebook, and Do it for us."""

from __future__ import annotations

from datetime import timedelta
from io import BytesIO, StringIO
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.accounts.models import User
from apps.core.roles import Role
from apps.notifications.models import Notification
from apps.payments.tests_allocation import build_other_school
from apps.schools.models import SchoolModule
from apps.students.models import Student

from . import reader
from .models import BatchStatus, HelpKind, HelpStatus, ImportBatch, MigrationFile, MigrationRequest
from .tests import ImportTestCase


def photo(name="page1.jpg") -> SimpleUploadedFile:
    buffer = BytesIO()
    Image.new("RGB", (40, 30), "white").save(buffer, format="JPEG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/jpeg")


def read_child(first="Ejiro", last="Okafor", **extra):
    child = {field: "" for field in reader.FIELDS}
    child.update(
        first_name=first, last_name=last, class_name="JSS 1", parent_name="Mrs Okafor",
        parent_phone="08035550000", hard_to_read=False,
    )
    child.update(extra)
    return child


def inline(function, *args):
    """Run the background reading in place."""
    return function(*args)


class HelpTestCase(ImportTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.team = User.objects.create_user("team", password="pw", role=Role.PLATFORM_OWNER)

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(reader, "_run", inline)
        patcher.start()
        self.addCleanup(patcher.stop)

    def snap(self, *files, **data):
        data.setdefault("branch", self.north.pk)
        return self.client.post(
            reverse("onboarding:snap"), {"pages": list(files or [photo()]), **data}
        )


class CsvTests(HelpTestCase):
    def test_a_csv_is_read_as_the_students_sheet(self):
        csv = (
            "Campus,Admission Number,First Name,Surname,Class,Parent / Guardian Name,"
            "Parent / Guardian Phone\nNorth,N7,Kemi,Ade,JSS 1,Mrs Ade,08031112222\n"
        )
        response = self.client.post(
            reverse("onboarding:index"),
            {"upload": SimpleUploadedFile("list.csv", csv.encode(), content_type="text/csv")},
        )
        self.assertEqual(response.status_code, 302)
        batch = ImportBatch.all_objects.latest("id")
        row = batch.rows.get()
        self.assertEqual(row.sheet, "students")
        self.assertEqual(row.raw["parent_phone"], "08031112222")  # the leading 0 is kept

    def test_the_student_import_takes_a_csv_too(self):
        csv = (
            "Admission Number,First Name,Surname,Class,Parent / Guardian Name,"
            "Parent / Guardian Phone\nN8,Uche,Eze,JSS 1,Mr Eze,08031113333\n"
        ).encode("cp1252")
        response = self.client.post(
            reverse("students:student_import"),
            {"upload": SimpleUploadedFile("list.csv", csv), "branch": self.north.pk},
        )
        self.assertEqual(response.status_code, 302, getattr(response, "context", None))
        self.assertEqual(response["Location"], reverse("students:student_import_review"))

    def test_the_import_page_shows_the_three_ways(self):
        response = self.client.get(reverse("onboarding:index"))
        self.assertContains(response, "Upload Excel or CSV")
        self.assertContains(response, reverse("onboarding:snap"))
        self.assertContains(response, reverse("onboarding:assist"))

    def test_import_records_is_on_for_a_school_that_never_chose(self):
        SchoolModule.objects.filter(school=self.school, key="onboarding").delete()
        self.assertEqual(self.client.get(reverse("onboarding:snap")).status_code, 200)


class SnapWithoutTheReaderTests(HelpTestCase):
    @override_settings(ANTHROPIC_API_KEY="")
    def test_photos_go_to_the_team(self):
        response = self.snap(contact_phone="0803 555 0000")
        help_request = MigrationRequest.all_objects.get()
        self.assertRedirects(response, help_request.get_absolute_url())
        self.assertEqual(help_request.status, HelpStatus.WITH_TEAM)
        self.assertEqual(help_request.contact_phone, "08035550000")
        self.assertEqual(help_request.files.get().content_type, "image/jpeg")
        self.assertTrue(Notification.objects.filter(recipient=self.team).exists())
        page = self.client.get(help_request.get_absolute_url())
        self.assertContains(page, "With the SchoolCord team")

    def test_a_photo_is_needed(self):
        response = self.client.post(reverse("onboarding:snap"), {"branch": self.north.pk})
        self.assertContains(response, "Add at least one photo.")
        self.assertFalse(MigrationRequest.all_objects.exists())

    def test_a_spreadsheet_is_not_a_photo(self):
        response = self.snap(SimpleUploadedFile("list.xlsx", b"x"))
        self.assertContains(response, "can&#x27;t be sent")

    def test_a_campus_is_asked_for_at_a_school_with_two(self):
        response = self.client.post(reverse("onboarding:snap"), {"pages": [photo()]})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(MigrationRequest.all_objects.exists())


@override_settings(ANTHROPIC_API_KEY="test-key")
class SnapWithTheReaderTests(HelpTestCase):
    def test_pages_are_read_into_a_batch_the_school_checks(self):
        children = [
            read_child(amount_owed="₦15,000"),
            read_child("Tobi", "Ade", hard_to_read=True),
        ]
        with mock.patch.object(reader, "_ask", return_value=children) as ask:
            self.snap(photo("a.jpg"))
        help_request = MigrationRequest.all_objects.get()
        self.assertEqual(help_request.status, HelpStatus.READY)
        self.assertIn("JSS 1", ask.call_args.args[2])
        batch = help_request.batch
        self.assertEqual(batch.status, BatchStatus.DRAFT)
        students = batch.rows.filter(sheet="students").order_by("id")
        self.assertEqual(students.count(), 2)
        first = students[0].raw
        self.assertEqual(first["campus"], "North")
        self.assertTrue(first["admission_number"].startswith(f"NB{help_request.pk}-"))
        fee = batch.rows.get(sheet="fees").raw
        self.assertEqual(fee["amount"], "15000")
        self.assertEqual(fee["kind"], "Opening balance")
        # Nothing is on the roll until the school imports it.
        self.assertFalse(Student.all_objects.filter(first_name="Ejiro").exists())
        self.assertTrue(Notification.objects.filter(recipient=self.owner).exists())
        page = self.client.get(help_request.get_absolute_url())
        self.assertContains(page, "Ready for you to check")
        self.assertContains(page, "Tobi Ade")
        self.assertContains(page, batch.get_absolute_url())

    def test_an_iphone_heic_photo_is_read_like_a_jpeg(self):
        from pillow_heif import from_pillow

        buffer = BytesIO()
        from_pillow(Image.new("RGB", (40, 30), "white")).save(buffer, format="HEIF")
        upload = SimpleUploadedFile("IMG_0001.HEIC", buffer.getvalue(), content_type="image/heic")
        with mock.patch.object(reader, "_ask", return_value=[read_child()]) as ask:
            self.snap(upload)
        help_request = MigrationRequest.all_objects.get()
        self.assertEqual(help_request.status, HelpStatus.READY)
        self.assertEqual(ask.call_args.args[0], "image/jpeg")
        self.assertEqual(help_request.files.get().read_error, "")

    def test_a_page_that_cannot_be_read_goes_to_the_team(self):
        with mock.patch.object(reader, "_ask", side_effect=reader.ReadError("Too blurry.")):
            self.snap()
        help_request = MigrationRequest.all_objects.get()
        self.assertEqual(help_request.status, HelpStatus.WITH_TEAM)
        self.assertEqual(help_request.files.get().read_error, "Too blurry.")
        self.assertTrue(Notification.objects.filter(recipient=self.team).exists())

    def test_a_busy_request_is_not_read_twice(self):
        with mock.patch.object(reader, "_ask", return_value=[read_child()]) as ask, \
                mock.patch.object(reader, "_run"):
            self.snap()
        help_request = MigrationRequest.all_objects.get()
        help_request.busy_until = timezone.now() + timedelta(minutes=1)
        help_request.save()
        with mock.patch.object(reader, "_ask", return_value=[read_child()]) as ask:
            reader.read_request(help_request.pk)
            ask.assert_not_called()

    def test_reading_picks_up_where_it_stopped(self):
        with mock.patch.object(reader, "_run"):
            self.snap()
        help_request = MigrationRequest.all_objects.get()
        self.assertEqual(help_request.status, HelpStatus.READING)
        with mock.patch.object(reader, "_ask", return_value=[read_child()]):
            self.client.get(help_request.get_absolute_url())
        help_request.refresh_from_db()
        self.assertEqual(help_request.status, HelpStatus.READY)


class AssistTests(HelpTestCase):
    def test_a_phone_number_is_needed(self):
        response = self.client.post(reverse("onboarding:assist"), {"branch": self.north.pk})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(MigrationRequest.all_objects.exists())

    def test_the_team_is_asked_and_any_file_can_be_sent(self):
        self.client.post(reverse("onboarding:assist"), {
            "contact_phone": "08035550000", "branch": self.north.pk, "note": "Two notebooks",
            "pages": [SimpleUploadedFile("old.xls", b"x"), photo()],
        })
        help_request = MigrationRequest.all_objects.get()
        self.assertEqual(help_request.kind, HelpKind.ASSISTED)
        self.assertEqual(help_request.status, HelpStatus.WITH_TEAM)
        self.assertEqual(help_request.files.count(), 2)
        self.assertTrue(Notification.objects.filter(recipient=self.team).exists())

    def test_another_school_cannot_see_it(self):
        self.client.post(reverse("onboarding:assist"), {
            "contact_phone": "08035550000", "branch": self.north.pk, "pages": [photo()],
        })
        help_request = MigrationRequest.all_objects.get()
        other = build_other_school()
        stranger = User.objects.create_user(
            "stranger", password="pw", role=Role.SCHOOL_OWNER, school=other.school
        )
        self.client.force_login(stranger)
        self.assertEqual(self.client.get(help_request.get_absolute_url()).status_code, 404)
        page = help_request.files.get()
        self.assertEqual(
            self.client.get(reverse("onboarding:help_file", args=[page.pk])).status_code, 404
        )


class TeamTests(HelpTestCase):
    def make_request(self):
        self.client.post(reverse("onboarding:assist"), {
            "contact_phone": "08035550000", "branch": self.north.pk, "pages": [photo()],
        })
        return MigrationRequest.all_objects.get()

    def test_the_team_sends_back_a_workbook_for_the_school_to_check(self):
        from .tests import student, workbook

        help_request = self.make_request()
        self.client.force_login(self.team)
        listing = self.client.get(reverse("records_help:list"))
        self.assertContains(listing, "Alpha")
        page = help_request.files.get()
        download = self.client.get(reverse("records_help:file", args=[page.pk]))
        self.assertEqual(download.status_code, 200)
        response = self.client.post(
            reverse("records_help:detail", args=[help_request.pk]),
            {"upload": workbook(students=[student("N5", "Kunle")])},
        )
        self.assertEqual(response.status_code, 302)
        help_request.refresh_from_db()
        self.assertEqual(help_request.status, HelpStatus.READY)
        self.assertEqual(help_request.batch.school, self.school)
        self.assertEqual(help_request.batch.status, BatchStatus.DRAFT)
        self.assertTrue(Notification.objects.filter(recipient=self.owner).exists())

    def test_a_school_cannot_open_the_team_list(self):
        response = self.client.get(reverse("records_help:list"))
        self.assertEqual(response.status_code, 302)

    def test_sent_files_are_removed_after_the_request_closes(self):
        help_request = self.make_request()
        help_request.status = HelpStatus.CLOSED
        help_request.closed_at = timezone.now() - timedelta(days=40)
        help_request.save()
        call_command("purge_import_files", "--days", "30", stdout=StringIO())
        self.assertFalse(MigrationFile.objects.get().file)


class AskTests(HelpTestCase):
    """What is sent to the reading service, and how its answer is read."""

    def answer(self, text, stop_reason="end_turn"):
        block = mock.Mock(type="text", text=text)
        return mock.Mock(stop_reason=stop_reason, content=[block])

    @override_settings(ANTHROPIC_API_KEY="test-key", NOTEBOOK_READER_MODEL="claude-opus-5-5")
    def test_the_photo_and_the_class_list_are_sent_and_the_rows_come_back(self):
        import json

        child = read_child(admission_number=" 001 ")
        with mock.patch("anthropic.Anthropic") as client:
            client.return_value.messages.create.return_value = self.answer(
                json.dumps({"children": [child, read_child(first="", last="")], "page_note": ""})
            )
            rows = reader._ask("image/jpeg", b"jpeg", ["JSS 1"])
        sent = client.return_value.messages.create.call_args.kwargs
        self.assertEqual(sent["model"], "claude-opus-5-5")
        self.assertEqual(sent["output_config"]["format"]["type"], "json_schema")
        content = sent["messages"][0]["content"]
        self.assertEqual(content[0]["type"], "image")
        self.assertIn("- JSS 1", content[1]["text"])
        self.assertEqual(len(rows), 1)  # a row with no name is dropped
        self.assertEqual(rows[0]["admission_number"], "001")

    @override_settings(ANTHROPIC_API_KEY="test-key")
    def test_a_refusal_is_a_page_for_the_team(self):
        with mock.patch("anthropic.Anthropic") as client:
            client.return_value.messages.create.return_value = self.answer("", "refusal")
            with self.assertRaises(reader.ReadError):
                reader._ask("image/jpeg", b"jpeg", [])
