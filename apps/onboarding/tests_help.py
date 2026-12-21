"""The three ways in: Excel or CSV, Snap your notebook, and Do it for us."""

from __future__ import annotations

from datetime import timedelta
from io import BytesIO, StringIO
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core import mail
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
from apps.students.models import Sex, Student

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
            # JSS 1 is ₦50,000 this term: only what is beyond that is carried over.
            read_child(amount_owed="₦65,000"),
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
        year = timezone.localdate().year
        self.assertEqual(first["admission_number"], f"ALP/{year}/001")
        self.assertEqual(students[1].raw["admission_number"], f"ALP/{year}/002")
        fee = batch.rows.get(sheet="fees").raw
        self.assertEqual(fee["amount"], "15000")
        self.assertEqual(fee["kind"], "Opening balance")
        # Nothing is on the roll until the school imports it.
        self.assertFalse(Student.all_objects.filter(first_name="Ejiro").exists())
        self.assertTrue(Notification.objects.filter(recipient=self.owner).exists())
        page = self.client.get(help_request.get_absolute_url())
        self.assertContains(page, "Ready for you to check")
        self.assertContains(page, 'value="Tobi"')
        self.assertContains(page, 'value="Ade"')
        self.assertNotContains(page, 'value="Ejiro"')  # only the hard ones, to start with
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


@override_settings(ANTHROPIC_API_KEY="test-key")
class NotebookPupilsTests(HelpTestCase):
    """Names off a register: numbered for the school, in a class, charged its fees."""

    def read(self, children, **data):
        with mock.patch.object(reader, "_ask", return_value=children):
            self.snap(photo("a.jpg"), **data)
        return MigrationRequest.all_objects.latest("id")

    def test_numbers_carry_on_from_the_school_s_own(self):
        year = timezone.localdate().year
        Student.all_objects.create(
            branch=self.north, school_class=self.n_class, admission_number=f"ALP/{year}/014",
            first_name="Old", last_name="Pupil", sex=Sex.FEMALE, parent_name="P",
            parent_phone="08031234567",
        )
        help_request = self.read([
            read_child("Ada", "One"),
            read_child("Bisi", "Two", admission_number="REG-7"),
            read_child("Chi", "Three"),
        ])
        numbers = [r.raw["admission_number"] for r in help_request.batch.rows.filter(
            sheet="students").order_by("number")]
        self.assertEqual(numbers, [f"ALP/{year}/015", "REG-7", f"ALP/{year}/016"])

    def test_a_pupil_with_no_parent_on_the_page_still_goes_in(self):
        help_request = self.read([read_child("Gare", "Ejiata", parent_name="", parent_phone="")])
        batch = help_request.batch
        self.assertTrue(batch.from_notebook)
        row = batch.rows.get(sheet="students")
        self.assertEqual(row.status, "ready", row.messages)
        self.client.post(reverse("onboarding:commit", args=[batch.pk]))
        child = Student.all_objects.get(first_name="Gare")
        self.assertEqual(child.parent_phone, "")
        self.assertEqual(child.school_class, self.n_class)

    def test_a_spreadsheet_still_needs_the_parent_and_says_which_column(self):
        from .tests import workbook

        response = self.client.post(reverse("onboarding:index"), {"upload": workbook(students=[{
            "campus": "North", "admission_number": "X1", "first_name": "No", "last_name": "Parent",
            "school_class": "JSS 1", "parent_name": "", "parent_phone": "",
        }])})
        self.assertEqual(response.status_code, 302)
        row = ImportBatch.all_objects.latest("id").rows.get(sheet="students")
        self.assertEqual(row.status, "problem")
        self.assertIn("Parent / Guardian Name is required and this cell is empty.", row.messages)

    def test_the_class_chosen_fills_pupils_with_none_and_its_fees_are_charged(self):
        help_request = self.read(
            [read_child("Joy", "Godfrey", class_name="", amount_owed="20000")],
            school_class=self.n_class.pk,
        )
        self.assertEqual(help_request.school_class, self.n_class)
        batch = help_request.batch
        self.assertEqual(batch.rows.get(sheet="students").raw["school_class"], "JSS 1")
        # ₦20,000 owed is within the class's ₦50,000: not charged on top of it.
        self.assertFalse(batch.rows.filter(sheet="fees").exists())
        self.client.post(reverse("onboarding:commit", args=[batch.pk]))
        child = Student.all_objects.get(first_name="Joy")
        from apps.students import fees

        self.assertEqual(fees.position_for(child).total_owed, 50000)

    def test_a_class_at_another_campus_is_refused(self):
        response = self.snap(photo(), school_class=self.s_class.pk)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(MigrationRequest.all_objects.exists())

    def test_pupils_an_import_left_out_can_be_tried_again(self):
        help_request = self.read([
            read_child("Ada", "One"),
            read_child("Bisi", "Two", class_name="Primary 9"),
        ])
        batch = help_request.batch
        self.client.post(reverse("onboarding:commit", args=[batch.pk]))
        batch.refresh_from_db()
        self.assertEqual(batch.status, BatchStatus.COMMITTED)
        page = self.client.get(batch.get_absolute_url())
        self.assertContains(page, "Try these pupils again")
        # The school fixes the class on the page, then tries the one left out.
        page_file = help_request.files.get()
        page_file.rows[1]["class_name"] = "JSS 1"
        page_file.save(update_fields=["rows"])
        response = self.client.post(reverse("onboarding:help_retry", args=[help_request.pk]))
        again = ImportBatch.all_objects.latest("id")
        self.assertRedirects(response, again.get_absolute_url())
        rows = list(again.rows.filter(sheet="students"))
        self.assertEqual([r.raw["first_name"] for r in rows], ["Bisi"])
        self.assertEqual(rows[0].status, "ready", rows[0].messages)


@override_settings(ANTHROPIC_API_KEY="test-key")
class ProgressTests(HelpTestCase):
    def setUp(self):
        super().setUp()
        # Reading waits here: nothing runs until a test says so.
        patcher = mock.patch.object(reader, "_run")
        patcher.start()
        self.addCleanup(patcher.stop)

    def sent(self, pages=2):
        self.snap(*[photo(f"p{n}.jpg") for n in range(pages)])
        return MigrationRequest.all_objects.get()

    def progress(self, help_request):
        response = self.client.get(reverse("onboarding:help_progress", args=[help_request.pk]))
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_the_steps_advance_as_pages_are_read(self):
        help_request = self.sent()
        data = self.progress(help_request)
        self.assertEqual(data["stage"], "reading")
        self.assertEqual([s["state"] for s in data["steps"]], ["done", "now", "waiting", "waiting"])
        self.assertEqual(data["steps"][1]["label"], "Reading page 1 of 2")
        self.assertEqual([p["state"] for p in data["pages"]], ["now", "waiting"])

        first = help_request.files.first()
        first.rows, first.read_at = [read_child()], timezone.now()
        first.save()
        data = self.progress(help_request)
        self.assertEqual(data["steps"][1]["label"], "Reading page 2 of 2")
        self.assertEqual(data["pages"][0], {"name": "p0.jpg", "state": "done", "pupils": 1})
        self.assertEqual((data["read"], data["total"]), (1, 2))

        help_request.files.update(read_at=timezone.now())
        data = self.progress(help_request)
        self.assertEqual(data["stage"], "checking")
        self.assertEqual([s["state"] for s in data["steps"]], ["done", "done", "now", "waiting"])

    def test_it_is_ready_when_the_batch_is_staged(self):
        help_request = self.sent(1)
        with mock.patch.object(reader, "_ask", return_value=[read_child()]):
            reader.read_request(help_request.pk)
        data = self.progress(help_request)
        self.assertEqual(data["stage"], "ready")
        self.assertTrue(all(step["state"] == "done" for step in data["steps"]))

    def test_the_page_draws_the_steps_and_polls(self):
        help_request = self.sent()
        page = self.client.get(help_request.get_absolute_url())
        self.assertContains(page, "data-help-progress")
        self.assertContains(page, reverse("onboarding:help_progress", args=[help_request.pk]))
        self.assertContains(page, "Checking names and classes")
        self.assertNotContains(page, "http-equiv")

    def test_another_school_cannot_watch_or_edit_it(self):
        help_request = self.sent()
        other = build_other_school()
        stranger = User.objects.create_user(
            "stranger-watch", password="pw", role=Role.SCHOOL_OWNER, school=other.school
        )
        self.client.force_login(stranger)
        self.assertEqual(
            self.client.get(reverse("onboarding:help_progress", args=[help_request.pk])).status_code, 404
        )
        self.assertEqual(
            self.client.post(reverse("onboarding:help_review", args=[help_request.pk])).status_code, 404
        )


@override_settings(ANTHROPIC_API_KEY="test-key")
class EditTheHardOnesTests(HelpTestCase):
    def setUp(self):
        super().setUp()
        children = [
            read_child("Ejiro", "Okafor"),
            read_child("Gare", "Ejiata", hard_to_read=True),
            read_child("Emmanuela", "Lucky", hard_to_read=True, amount_owed="9000"),
        ]
        with mock.patch.object(reader, "_ask", return_value=children):
            self.snap()
        self.help = MigrationRequest.all_objects.get()
        self.page = self.help.files.get()
        self.url = reverse("onboarding:help_review", args=[self.help.pk])

    def post(self, **values):
        """Post the form as drawn, with the given fields changed."""
        data = {}
        for item in self.items:
            for field in ("first_name", "last_name", "class_name", "parent_phone", "amount_owed"):
                data[f"{item}-{field}"] = values.get(f"{item}-{field}", self.page.rows[int(item.split('-')[1])][field])
        return self.client.post(self.url, data)

    @property
    def items(self):
        return [f"f{self.page.pk}-1", f"f{self.page.pk}-2"]

    def test_only_the_hard_ones_are_drawn_to_edit(self):
        page = self.client.get(self.help.get_absolute_url())
        self.assertContains(page, "Check these 2")
        self.assertContains(page, 'value="Gare"')
        self.assertContains(page, 'value="Emmanuela"')
        self.assertNotContains(page, 'value="Ejiro"')
        self.assertContains(page, self.url)
        self.assertContains(page, "?inline=1")

    def test_everyone_can_be_shown(self):
        page = self.client.get(self.help.get_absolute_url() + "?all=1")
        self.assertContains(page, "Everyone we read")
        self.assertContains(page, 'value="Ejiro"')

    def test_a_correction_is_saved_and_the_batch_rebuilt(self):
        old = self.help.batch
        response = self.post(**{f"{self.items[0]}-first_name": "Gary", f"{self.items[0]}-last_name": "Ejiata",
                                f"{self.items[1]}-parent_phone": "+234 803 111 2222"})
        self.assertRedirects(response, self.help.get_absolute_url())
        self.page.refresh_from_db()
        self.assertEqual(self.page.rows[1]["first_name"], "Gary")
        self.assertEqual(self.page.rows[2]["parent_phone"], "08031112222")
        self.assertFalse(self.page.rows[1]["hard_to_read"])
        self.assertFalse(self.page.rows[2]["hard_to_read"])
        self.assertEqual(self.page.rows[0]["first_name"], "Ejiro")  # untouched
        self.help.refresh_from_db()
        self.assertNotEqual(self.help.batch_id, old.pk)
        self.assertFalse(ImportBatch.objects.filter(pk=old.pk).exists())
        self.assertEqual(self.help.batch.status, BatchStatus.DRAFT)
        names = set(self.help.batch.rows.filter(sheet="students").values_list("raw__first_name", flat=True))
        self.assertEqual(names, {"Ejiro", "Gary", "Emmanuela"})
        page = self.client.get(self.help.get_absolute_url())
        self.assertContains(page, "Nothing hard to read.")

    def test_a_bad_phone_or_a_missing_name_saves_nothing(self):
        response = self.post(**{f"{self.items[0]}-first_name": "", f"{self.items[0]}-last_name": "",
                                f"{self.items[1]}-parent_phone": "123"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Write the pupil&#x27;s name.")
        self.assertContains(response, "Write the phone like 08031234567")
        self.page.refresh_from_db()
        self.assertEqual(self.page.rows[1]["first_name"], "Gare")
        self.assertTrue(self.page.rows[1]["hard_to_read"])
        self.assertEqual(self.help.batch_id, MigrationRequest.all_objects.get().batch_id)

    def test_an_amount_must_be_digits(self):
        response = self.post(**{f"{self.items[1]}-amount_owed": "plenty"})
        self.assertContains(response, "Write what is owed in digits")

    def test_a_started_import_cannot_be_edited(self):
        ImportBatch.objects.filter(pk=self.help.batch_id).update(status=BatchStatus.COMMITTED)
        response = self.post(**{f"{self.items[0]}-first_name": "Gary"})
        self.assertRedirects(response, self.help.get_absolute_url())
        self.page.refresh_from_db()
        self.assertEqual(self.page.rows[1]["first_name"], "Gare")
        self.assertNotContains(self.client.get(self.help.get_absolute_url()), "Check these")

    def test_the_photo_opens_in_the_browser_when_asked(self):
        url = reverse("onboarding:help_file", args=[self.page.pk])
        self.assertIn("attachment", self.client.get(url)["Content-Disposition"])
        self.assertIn("inline", self.client.get(url + "?inline=1")["Content-Disposition"])


@override_settings(ANTHROPIC_API_KEY="test-key", PLATFORM_OWNER_EMAIL="owner@example.com",
                   FOUNDING_NOTIFY_EMAIL="", PUBLIC_BASE_URL="https://example.com")
class WhenPreparingTheListFailsTests(HelpTestCase):
    def snap_with_a_storage_failure(self):
        with mock.patch.object(reader, "_ask", return_value=[read_child()]), \
                mock.patch("apps.onboarding.staging.stage", side_effect=OSError("bucket said no")):
            self.snap()
        return MigrationRequest.all_objects.get()

    def test_the_request_goes_to_the_team_instead_of_waiting_for_ever(self):
        help_request = self.snap_with_a_storage_failure()
        self.assertEqual(help_request.status, HelpStatus.WITH_TEAM)
        self.assertEqual(help_request.reader_note, "We couldn't prepare your list. The team has been told.")
        self.assertIsNone(help_request.busy_until)
        self.assertTrue(Notification.objects.filter(recipient=self.team).exists())
        data = self.client.get(reverse("onboarding:help_progress", args=[help_request.pk])).json()
        self.assertEqual(data["stage"], "team")  # the page stops polling
        self.assertContains(self.client.get(help_request.get_absolute_url()), "With the SchoolCord team")

    def test_the_owner_is_emailed_when_photos_arrive_and_again_if_the_list_fails(self):
        help_request = self.snap_with_a_storage_failure()
        link = f"https://example.com{reverse('records_help:detail', args=[help_request.pk])}"
        self.assertEqual([m.to for m in mail.outbox], [["owner@example.com"]] * 2)
        arrived, failed = mail.outbox
        self.assertIn(help_request.school.name, arrived.subject)
        self.assertIn("new Snap your notebook", arrived.subject)
        self.assertIn("sent 1 file", arrived.body)
        self.assertIn("The AI is reading them.", arrived.body)
        self.assertIn(link, arrived.body)
        self.assertIn("couldn't prepare your list", failed.body)
        self.assertIn(link, failed.body)

    def test_one_email_when_the_photos_arrive_and_the_reading_goes_well(self):
        with mock.patch.object(reader, "_ask", return_value=[read_child()]):
            self.snap(photo("a.jpg"), photo("b.jpg"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("sent 2 files", mail.outbox[0].body)

    def test_the_phone_number_is_in_the_email_when_one_was_given(self):
        self.snap(photo(), contact_phone="08035550000")
        self.assertIn("08035550000", mail.outbox[0].body)

    @override_settings(PLATFORM_OWNER_EMAIL="", FOUNDING_NOTIFY_EMAIL="")
    def test_no_address_means_no_email_and_no_crash(self):
        self.snap_with_a_storage_failure()
        self.assertEqual(mail.outbox, [])

    def test_a_request_sent_to_the_team_is_emailed_once(self):
        self.client.post(reverse("onboarding:assist"), {
            "contact_phone": "08035550000", "branch": self.north.pk, "pages": [photo()],
        })
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Do it for us", mail.outbox[0].subject)

    def test_the_file_types_the_app_takes_are_known_to_the_server(self):
        import mimetypes

        self.assertEqual(mimetypes.guess_type("list.xlsx")[0],
                         "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.assertEqual(mimetypes.guess_type("IMG_1.heic")[0], "image/heic")
        self.assertEqual(mimetypes.guess_type("a.csv")[0], "text/csv")
        self.assertEqual(mimetypes.guess_type("scan.webp")[0], "image/webp")


@override_settings(ANTHROPIC_API_KEY="test-key")
class WhenSavingCorrectionsCannotRebuildTests(HelpTestCase):
    def test_a_failed_rebuild_keeps_the_old_list_and_says_so(self):
        with mock.patch.object(reader, "_ask", return_value=[read_child("Gare", "Ejiata", hard_to_read=True)]):
            self.snap()
        help_request = MigrationRequest.all_objects.get()
        old = help_request.batch_id
        page = help_request.files.get()
        with mock.patch("apps.onboarding.staging.stage", side_effect=OSError("bucket said no")):
            response = self.client.post(reverse("onboarding:help_review", args=[help_request.pk]), {
                f"f{page.pk}-0-first_name": "Gary", f"f{page.pk}-0-last_name": "Ejiata",
                f"f{page.pk}-0-class_name": "JSS 1", f"f{page.pk}-0-parent_phone": "",
                f"f{page.pk}-0-amount_owed": "",
            }, follow=True)
        self.assertContains(response, "could not be rebuilt")
        help_request.refresh_from_db()
        self.assertEqual(help_request.batch_id, old)
        self.assertTrue(ImportBatch.objects.filter(pk=old).exists())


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
