from datetime import datetime, timedelta
from decimal import Decimal
from unittest import mock

from django.core.management import call_command
from django.test import TestCase, override_settings

from . import config
from .alerts import LAGOS, parse_alert
from apps.schools.models import School, SchoolStatus

from .matching import name_score, record_alert, resolve_go_live_auto, resolve_go_live_near, resolve_near_match
from .models import AlertStatus, BankAlert, GoLive, GoLiveStatus, PassKind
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


def waiting_school(name="Bright Future Schools Ltd", school_name="Bright Future School", amount=20_000,
                   when=None, status=GoLiveStatus.SETUP):
    """A school in setup that picked a pass costing ``amount`` and saw its price at ``when``."""
    when = when or datetime(2026, 12, 16, 12, 0, tzinfo=LAGOS)
    school = School.all_objects.create(name=school_name, status=SchoolStatus.SETUP)
    return GoLive.objects.create(
        school=school, status=status, paying_account_name=name, tier=2, term_price=60_000,
        pass_kind=PassKind.WEEK, amount_due=amount, priced_at=when, price_valid_until=when + timedelta(days=7),
    )


@mock.patch("apps.founding.notify.send_telegram", return_value=True)
class MatcherTests(TestCase):
    """Alerts are matched to the pass a school in setup picked (the alert is ₦20,000)."""

    def test_clear_match_makes_the_school_live(self, telegram):
        go_live = waiting_school()
        with self.captureOnCommitCallbacks(execute=True):
            alert, created = record_alert(GTB)
        self.assertTrue(created)
        self.assertEqual(alert.status, AlertStatus.MATCHED)
        go_live.refresh_from_db()
        self.assertEqual(go_live.status, GoLiveStatus.LIVE)
        self.assertEqual(alert.go_live, go_live)
        self.assertIn("Live: Bright Future School", telegram.call_args.args[0])

    def test_the_same_alert_is_never_counted_twice(self, telegram):
        waiting_school()
        record_alert(GTB)
        forwarded_again = GTB.replace("Date: Wed, 17 Dec 2026 at 10:32", "Date: Wed, 17 Dec 2026 at 11:00")
        alert, created = record_alert(forwarded_again)
        self.assertFalse(created)
        self.assertEqual(BankAlert.objects.count(), 1)

    def test_wrong_amount_does_not_match(self, telegram):
        go_live = waiting_school(amount=10_000)
        alert, _ = record_alert(GTB)
        self.assertEqual(alert.status, AlertStatus.UNMATCHED)
        go_live.refresh_from_db()
        self.assertEqual(go_live.status, GoLiveStatus.SETUP)

    def test_applications_are_never_matched(self, telegram):
        make_application()  # an older quote; there is no slot fee to pay any more
        alert, _ = record_alert(GTB)
        self.assertEqual(alert.status, AlertStatus.UNMATCHED)

    def test_outside_the_window_does_not_match(self, telegram):
        waiting_school(when=datetime(2026, 12, 1, tzinfo=LAGOS))  # expired 8 Dec
        alert, _ = record_alert(GTB)
        self.assertEqual(alert.status, AlertStatus.UNMATCHED)

    def test_paid_before_seeing_the_price_does_not_match(self, telegram):
        waiting_school(when=datetime(2026, 12, 18, tzinfo=LAGOS))
        alert, _ = record_alert(GTB)
        self.assertEqual(alert.status, AlertStatus.UNMATCHED)

    def test_near_name_asks_on_telegram(self, telegram):
        go_live = waiting_school(name="Bright Future Academy", school_name="Sunrise College")
        with self.captureOnCommitCallbacks(execute=True):
            alert, _ = record_alert(GTB)
        self.assertEqual(alert.status, AlertStatus.NEAR)
        go_live.refresh_from_db()
        self.assertEqual(go_live.status, GoLiveStatus.SETUP)
        text, buttons = telegram.call_args.args
        self.assertIn("Is this a go-live payment?", text)
        self.assertEqual(buttons[0][0]["callback_data"], f"gc:{alert.pk}:{go_live.pk}")
        self.assertEqual(buttons[0][1]["callback_data"], f"gr:{alert.pk}:{go_live.pk}")

    def test_late_payment_is_a_near_match(self, telegram):
        waiting_school(when=datetime(2026, 12, 8, tzinfo=LAGOS))  # expired 15 Dec, paid 17 Dec
        alert, _ = record_alert(GTB)
        self.assertEqual(alert.status, AlertStatus.NEAR)

    def test_two_clear_candidates_ask_instead_of_guessing(self, telegram):
        waiting_school()
        waiting_school(school_name="Bright Future Annex")
        with self.captureOnCommitCallbacks(execute=True):
            alert, _ = record_alert(GTB)
        self.assertEqual(alert.status, AlertStatus.NEAR)
        self.assertEqual(telegram.call_count, 2)
        self.assertFalse(GoLive.objects.filter(status=GoLiveStatus.LIVE).exists())

    def test_live_schools_are_not_candidates(self, telegram):
        waiting_school(status=GoLiveStatus.LIVE)
        alert, _ = record_alert(GTB)
        self.assertEqual(alert.status, AlertStatus.UNMATCHED)

    def test_blank_paying_name_falls_back_to_the_school_name(self, telegram):
        go_live = waiting_school(name="", school_name="Bright Future Schools")
        alert, _ = record_alert(GTB)
        self.assertEqual(alert.status, AlertStatus.MATCHED)
        go_live.refresh_from_db()
        self.assertEqual(go_live.status, GoLiveStatus.LIVE)

    def test_clear_match_offers_a_one_tap_check(self, telegram):
        go_live = waiting_school()
        with self.captureOnCommitCallbacks(execute=True):
            alert, _ = record_alert(GTB)
        text, buttons = telegram.call_args.args
        self.assertEqual(buttons[0][0]["callback_data"], f"lc:{alert.pk}:{go_live.pk}")
        self.assertEqual(buttons[0][1]["callback_data"], f"lu:{alert.pk}:{go_live.pk}")
        self.assertIn("Confirmed", resolve_go_live_auto(alert.pk, go_live.pk, confirm=True))
        self.assertEqual(BankAlert.objects.get(pk=alert.pk).status, AlertStatus.CONFIRMED)

    def test_undo_a_clear_match(self, telegram):
        go_live = waiting_school()
        alert, _ = record_alert(GTB)
        self.assertIn("back in setup", resolve_go_live_auto(alert.pk, go_live.pk, confirm=False))
        go_live.refresh_from_db()
        self.assertEqual(go_live.status, GoLiveStatus.SETUP)
        alert.refresh_from_db()
        self.assertEqual((alert.status, alert.go_live), (AlertStatus.REJECTED, None))
        self.assertIn("Already handled", resolve_go_live_auto(alert.pk, go_live.pk, confirm=False))

    def test_confirm_and_reject(self, telegram):
        go_live = waiting_school(name="Bright Future Academy", school_name="Sunrise College")
        alert, _ = record_alert(GTB)
        self.assertIn("Confirmed", resolve_go_live_near(alert.pk, go_live.pk, confirm=True))
        go_live.refresh_from_db()
        self.assertEqual(go_live.status, GoLiveStatus.LIVE)
        self.assertIn("Already handled", resolve_go_live_near(alert.pk, go_live.pk, confirm=True))

        other = waiting_school(name="Bright Future Academy", school_name="Other College")
        alert2, _ = record_alert(GTB.replace("10:31:22", "10:45:00"))
        self.assertIn("Rejected", resolve_go_live_near(alert2.pk, other.pk, confirm=False))
        other.refresh_from_db()
        self.assertEqual(other.status, GoLiveStatus.SETUP)
        self.assertEqual(BankAlert.objects.get(pk=alert2.pk).status, AlertStatus.REJECTED)

    def test_older_application_buttons_still_answer(self, telegram):
        """A Telegram button sent before passes still settles its alert."""
        app = make_application(name="Bright Future Academy")
        alert = BankAlert.objects.create(
            fingerprint="old", raw_text="x", amount=Decimal(20_000), sender_name="BRIGHT FUTURE",
            occurred_at=datetime(2026, 12, 17, 10, 0, tzinfo=LAGOS), status=AlertStatus.NEAR,
        )
        self.assertIn("Rejected", resolve_near_match(alert.pk, app.pk, confirm=False))

    def test_unreadable_alert_is_kept_and_not_matched(self, telegram):
        alert, _ = record_alert("Your statement is ready")
        self.assertEqual(alert.status, AlertStatus.UNREADABLE)


@override_settings(FOUNDING_IMAP_HOST="imap.example.com", FOUNDING_IMAP_USER="alerts@example.com", FOUNDING_IMAP_PASSWORD="pw")
class ReadAlertsCommandTests(TestCase):
    def test_reads_unseen_and_marks_them_read(self):
        go_live = waiting_school()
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
        go_live.refresh_from_db()
        self.assertEqual(go_live.status, GoLiveStatus.LIVE)
