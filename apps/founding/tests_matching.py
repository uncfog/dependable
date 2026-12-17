from datetime import datetime
from decimal import Decimal
from unittest import mock

from django.core.management import call_command
from django.test import TestCase, override_settings

from . import config
from .alerts import LAGOS, parse_alert
from .matching import name_score, record_alert, resolve_auto_match, resolve_near_match
from .models import AlertStatus, BankAlert, PioneerApplication, Status
from .testing import make_application

GTB = """---------- Forwarded message ---------
From: GeNS <gens@gtbank.com>
Date: Wed, 17 Dec 2026 at 10:32
Subject: GeNS Transaction Alert [Credit: NGN 20,000.00]
To: <school@example.com>

Account Number : 01234****89
Description : TRANSFER FROM BRIGHT FUTURE SCHOOLS LTD/0001234
Amount : NGN 20,000.00
Value Date : 17-Dec-2026
Time of Transaction : 10:31:22 AM
Transaction Type : Credit
"""

APP_STYLE = "You received ₦20,000.00 from ADA CHIOMA OBI on 17/12/2026 at 09:15. Your new balance is ₦520,000.00"

ACCESS_HTML = (
    "<table><tr><td>Txn Type</td><td>Credit</td></tr>"
    "<tr><td>Amt</td><td>NGN20,000.00</td></tr>"
    "<tr><td>Desc</td><td>NIP/FROM BRIGHT FUTURE SCHO/REF 99</td></tr>"
    "<tr><td>Date</td><td>2026-12-17 14:05</td></tr></table>"
)

DEBIT = "Debit Alert\nAmount: NGN 20,000.00\nDescription: TRANSFER TO ADA OBI\nDate: 17-Dec-2026 10:00"

class ParserTests(TestCase):
    def test_gtbank_style(self):
        parsed = parse_alert(GTB)
        self.assertEqual(parsed.amount, Decimal("20000.00"))
        self.assertEqual(parsed.sender_name, "BRIGHT FUTURE SCHOOLS LTD")
        self.assertEqual(parsed.occurred_at, datetime(2026, 12, 17, 10, 31, 22, tzinfo=LAGOS))
        self.assertTrue(parsed.has_time)

    def test_app_style(self):
        parsed = parse_alert(APP_STYLE)
        self.assertEqual((parsed.amount, parsed.sender_name), (Decimal("20000.00"), "ADA CHIOMA OBI"))
        self.assertEqual(parsed.occurred_at, datetime(2026, 12, 17, 9, 15, tzinfo=LAGOS))

    def test_html_table_style(self):
        parsed = parse_alert(ACCESS_HTML)
        self.assertEqual((parsed.amount, parsed.sender_name), (Decimal("20000.00"), "BRIGHT FUTURE SCHO"))
        self.assertEqual(parsed.occurred_at, datetime(2026, 12, 17, 14, 5, tzinfo=LAGOS))

    def test_debits_are_refused(self):
        self.assertIsNone(parse_alert(DEBIT))

    def test_without_a_date_uses_the_email_date(self):
        sent = datetime(2026, 12, 17, 8, 0, tzinfo=LAGOS)
        parsed = parse_alert("Credit\nAmount: NGN 10,000.00\nSender: ADA OBI", fallback_time=sent)
        self.assertEqual(parsed.occurred_at, sent)

    def test_date_without_time(self):
        parsed = parse_alert("Credit\nAmount: NGN 10,000.00\nSender: ADA OBI\nValue Date: 17-Dec-2026")
        self.assertFalse(parsed.has_time)

    def test_unreadable(self):
        self.assertIsNone(parse_alert("Hello, your statement is ready."))


class NameScoreTests(TestCase):
    def test_clear(self):
        for given, alert in (
            ("Bright Future Schools Ltd", "BRIGHT FUTURE SCHOOLS LIMITED"),
            ("Ada Obi", "OBI ADA CHIOMA"),
            ("Mrs Ada Obi", "ADA OBI"),
            ("Bright Future Schools", "BRIGHT FUTURE SCHO"),
        ):
            with self.subTest(given=given, alert=alert):
                self.assertGreaterEqual(name_score(given, alert), config.CLEAR_NAME_SCORE)

    def test_near(self):
        score = name_score("Bright Future Academy", "BRIGHT FUTURE SCHOOLS LTD")
        self.assertGreaterEqual(score, config.NEAR_NAME_SCORE)
        self.assertLess(score, config.CLEAR_NAME_SCORE)

    def test_one_word_is_never_clear(self):
        self.assertLess(name_score("Ada", "ADA JOHNSON"), config.CLEAR_NAME_SCORE)

    def test_different(self):
        self.assertLess(name_score("Ada Obi", "TUNDE BAKARE"), config.NEAR_NAME_SCORE)


@mock.patch("apps.founding.notify.send_telegram", return_value=True)
class MatcherTests(TestCase):
    def test_clear_match_marks_slot_paid(self, telegram):
        app = make_application()  # tier 2: slot fee ₦20,000
        with self.captureOnCommitCallbacks(execute=True):
            alert, created = record_alert(GTB)
        self.assertTrue(created)
        self.assertEqual(alert.status, AlertStatus.MATCHED)
        app.refresh_from_db()
        self.assertEqual(app.status, Status.SLOT_PAID)
        self.assertIsNotNone(app.slot_paid_at)
        self.assertEqual(alert.application, app)
        self.assertIn("Slot paid: Bright Future School", telegram.call_args.args[0])

    def test_the_same_alert_is_never_counted_twice(self, telegram):
        make_application()
        record_alert(GTB)
        forwarded_again = GTB.replace("Date: Wed, 17 Dec 2026 at 10:32", "Date: Wed, 17 Dec 2026 at 11:00")
        alert, created = record_alert(forwarded_again)
        self.assertFalse(created)
        self.assertEqual(BankAlert.objects.count(), 1)

    def test_wrong_amount_does_not_match(self, telegram):
        app = make_application(students=100)  # tier 1: slot fee ₦10,000
        alert, _ = record_alert(GTB)
        self.assertEqual(alert.status, AlertStatus.UNMATCHED)
        app.refresh_from_db()
        self.assertEqual(app.status, Status.QUOTED)

    def test_outside_the_window_does_not_match(self, telegram):
        make_application(when=datetime(2026, 12, 1, tzinfo=LAGOS))  # expired 8 Dec
        alert, _ = record_alert(GTB)
        self.assertEqual(alert.status, AlertStatus.UNMATCHED)

    def test_paid_before_applying_does_not_match(self, telegram):
        make_application(when=datetime(2026, 12, 18, tzinfo=LAGOS))
        alert, _ = record_alert(GTB)
        self.assertEqual(alert.status, AlertStatus.UNMATCHED)

    def test_near_name_asks_on_telegram(self, telegram):
        app = make_application(name="Bright Future Academy")
        with self.captureOnCommitCallbacks(execute=True):
            alert, _ = record_alert(GTB)
        self.assertEqual(alert.status, AlertStatus.NEAR)
        app.refresh_from_db()
        self.assertEqual(app.status, Status.QUOTED)
        text, buttons = telegram.call_args.args
        self.assertIn("Is this a slot fee?", text)
        self.assertEqual(buttons[0][0]["callback_data"], f"fc:{alert.pk}:{app.pk}")
        self.assertEqual(buttons[0][1]["callback_data"], f"fr:{alert.pk}:{app.pk}")

    def test_late_payment_is_a_near_match(self, telegram):
        make_application(when=datetime(2026, 12, 8, tzinfo=LAGOS))  # expired 15 Dec, paid 17 Dec
        alert, _ = record_alert(GTB)
        self.assertEqual(alert.status, AlertStatus.NEAR)

    def test_two_clear_candidates_ask_instead_of_guessing(self, telegram):
        make_application()
        make_application(school_name="Bright Future Annex")
        with self.captureOnCommitCallbacks(execute=True):
            alert, _ = record_alert(GTB)
        self.assertEqual(alert.status, AlertStatus.NEAR)
        self.assertEqual(telegram.call_count, 2)
        self.assertFalse(PioneerApplication.objects.filter(status=Status.SLOT_PAID).exists())

    def test_waiting_and_paid_applications_are_not_candidates(self, telegram):
        make_application(status=Status.WAITING)
        make_application(status=Status.SLOT_PAID)
        alert, _ = record_alert(GTB)
        self.assertEqual(alert.status, AlertStatus.UNMATCHED)

    def test_blank_paying_name_falls_back_to_the_school_name(self, telegram):
        app = make_application(name="", school_name="Bright Future Schools")
        alert, _ = record_alert(GTB)
        self.assertEqual(alert.status, AlertStatus.MATCHED)
        app.refresh_from_db()
        self.assertEqual(app.status, Status.SLOT_PAID)

    def test_clear_match_offers_a_one_tap_check(self, telegram):
        app = make_application()
        with self.captureOnCommitCallbacks(execute=True):
            alert, _ = record_alert(GTB)
        text, buttons = telegram.call_args.args
        self.assertEqual(buttons[0][0]["callback_data"], f"ac:{alert.pk}:{app.pk}")
        self.assertEqual(buttons[0][1]["callback_data"], f"au:{alert.pk}:{app.pk}")
        self.assertIn("Confirmed", resolve_auto_match(alert.pk, app.pk, confirm=True))
        self.assertEqual(BankAlert.objects.get(pk=alert.pk).status, AlertStatus.CONFIRMED)

    def test_undo_a_clear_match(self, telegram):
        app = make_application()
        alert, _ = record_alert(GTB)
        self.assertIn("Undone", resolve_auto_match(alert.pk, app.pk, confirm=False))
        app.refresh_from_db()
        self.assertEqual((app.status, app.slot_paid_at), (Status.QUOTED, None))
        alert.refresh_from_db()
        self.assertEqual((alert.status, alert.application), (AlertStatus.REJECTED, None))
        self.assertIn("Already handled", resolve_auto_match(alert.pk, app.pk, confirm=False))

    def test_confirm_and_reject(self, telegram):
        app = make_application(name="Bright Future Academy")
        alert, _ = record_alert(GTB)
        self.assertIn("Confirmed", resolve_near_match(alert.pk, app.pk, confirm=True))
        app.refresh_from_db()
        self.assertEqual(app.status, Status.SLOT_PAID)
        self.assertIn("Already handled", resolve_near_match(alert.pk, app.pk, confirm=True))

        other = make_application(name="Bright Future Academy", students=201)
        alert2, _ = record_alert(GTB.replace("10:31:22", "10:45:00"))
        self.assertIn("Rejected", resolve_near_match(alert2.pk, other.pk, confirm=False))
        other.refresh_from_db()
        self.assertEqual(other.status, Status.QUOTED)
        self.assertEqual(BankAlert.objects.get(pk=alert2.pk).status, AlertStatus.REJECTED)

    def test_unreadable_alert_is_kept_and_not_matched(self, telegram):
        alert, _ = record_alert("Your statement is ready")
        self.assertEqual(alert.status, AlertStatus.UNREADABLE)


@override_settings(FOUNDING_IMAP_HOST="imap.example.com", FOUNDING_IMAP_USER="alerts@example.com", FOUNDING_IMAP_PASSWORD="pw")
class ReadAlertsCommandTests(TestCase):
    def test_reads_unseen_and_marks_them_read(self):
        make_application()
        raw = ("From: gens@gtbank.com\r\nSubject: Credit alert\r\nDate: Wed, 17 Dec 2026 10:32:00 +0100\r\n"
               "Content-Type: text/plain; charset=utf-8\r\n\r\n" + GTB.split("\n\n", 1)[1]).encode()
        box = mock.MagicMock()
        box.__enter__.return_value = box
        box.search.return_value = ("OK", [b"1 2"])
        box.fetch.return_value = ("OK", [(b"1 (RFC822)", raw)])
        with mock.patch("imaplib.IMAP4_SSL", return_value=box), \
                mock.patch("apps.founding.notify.send_telegram", return_value=True):
            call_command("founding_read_alerts", stdout=mock.MagicMock())
        self.assertEqual(BankAlert.objects.count(), 1)
        self.assertEqual(box.store.call_count, 2)
        self.assertEqual(PioneerApplication.objects.get().status, Status.SLOT_PAID)
