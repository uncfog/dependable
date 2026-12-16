"""Money fields: commas and ₦ as typed, plain digits still accepted (the 16 Dec review)."""

from decimal import Decimal

from django.test import SimpleTestCase

from apps.fees.forms import FeeComponentForm
from apps.payments.shared_forms import _money_input

from .forms import MoneyField, MoneyInput


class MoneyFieldTests(SimpleTestCase):
    def test_commas_naira_and_plain_digits(self):
        field = MoneyField()
        for typed in ("50,000", "₦50,000", "50000", " 50,000.00 "):
            with self.subTest(typed=typed):
                self.assertEqual(field.clean(typed), Decimal("50000"))

    def test_nonsense_is_refused(self):
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            MoneyField().clean("fifty")

    def test_the_box_shows_commas_and_a_grey_example(self):
        html = MoneyInput().render("amount", Decimal("1250000"))
        self.assertIn('value="1,250,000"', html)
        self.assertIn("data-money", html)
        self.assertIn('placeholder="e.g. 50,000"', html)
        self.assertNotIn('type="number"', html)

    def test_fee_lines_and_shares_use_it(self):
        self.assertIn("data-money", str(FeeComponentForm()["amount"]))
        self.assertIn("data-money", _money_input().render("share_1", ""))
