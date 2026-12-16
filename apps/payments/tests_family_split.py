"""The rules for sharing one payment between children: allocation.plan_split.

The record screen that uses them is tested in tests_record.py.
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from django.test import SimpleTestCase


from . import allocation

D = Decimal


def child(pk, owed, oldest=None, name=None):
    return allocation.SplitChild(
        student=SimpleNamespace(pk=pk, full_name=name or f"Child {pk}"),
        owed=D(owed),
        oldest=oldest,
    )


class PlanSplitTests(SimpleTestCase):
    def test_oldest_first_clears_the_oldest_debt_then_the_next(self):
        kids = [child(1, "55000", oldest=(2026, 1)), child(2, "30000", oldest=(2025, 3))]
        self.assertEqual(
            allocation.plan_split("40000", kids, "oldest"), {2: D("30000"), 1: D("10000")}
        )

    def test_oldest_first_with_enough_for_everyone(self):
        kids = [child(1, "55000", oldest=(2026, 1)), child(2, "30000", oldest=(2025, 3))]
        self.assertEqual(
            allocation.plan_split("85000", kids, "oldest"), {2: D("30000"), 1: D("55000")}
        )

    def test_oldest_first_breaks_ties_by_the_larger_debt(self):
        kids = [child(1, "10000", oldest=(2026, 1)), child(2, "20000", oldest=(2026, 1))]
        self.assertEqual(allocation.plan_split("5000", kids, "oldest"), {2: D("5000")})

    def test_someone_who_owes_nothing_gets_nothing(self):
        kids = [child(1, "0"), child(2, "20000", oldest=(2026, 1))]
        self.assertEqual(allocation.plan_split("50000", kids, "oldest"), {2: D("20000")})

    def test_equally_splits_evenly(self):
        kids = [child(1, "50000"), child(2, "50000")]
        self.assertEqual(
            allocation.plan_split("60000", kids, "equal"), {1: D("30000"), 2: D("30000")}
        )

    def test_equally_never_gives_more_than_owed_and_reshares_the_rest(self):
        kids = [child(1, "10000"), child(2, "50000"), child(3, "50000")]
        self.assertEqual(
            allocation.plan_split("70000", kids, "equal"),
            {1: D("10000"), 2: D("30000"), 3: D("30000")},
        )

    def test_equally_gives_a_leftover_kobo_to_the_first_child(self):
        kids = [child(1, "50000"), child(2, "50000"), child(3, "50000")]
        shares = allocation.plan_split("100.00", kids, "equal")
        self.assertEqual(sum(shares.values()), D("100.00"))
        self.assertEqual(shares[1], D("33.34"))
        self.assertEqual(shares[2], D("33.33"))

    def test_more_than_everyone_owes_leaves_the_rest_unshared(self):
        kids = [child(1, "10000"), child(2, "20000")]
        for mode in ("oldest", "equal"):
            with self.subTest(mode=mode):
                shares = allocation.plan_split("50000", kids, mode)
                self.assertEqual(sum(shares.values()), D("30000"))

    def test_custom_takes_the_typed_amounts(self):
        kids = [child(1, "50000"), child(2, "50000")]
        self.assertEqual(
            allocation.plan_split("60000", kids, "custom", {1: D("45000"), 2: D("15000")}),
            {1: D("45000"), 2: D("15000")},
        )

    def test_custom_may_leave_some_unshared(self):
        kids = [child(1, "50000"), child(2, "50000")]
        self.assertEqual(
            allocation.plan_split("60000", kids, "custom", {1: D("10000"), 2: None}),
            {1: D("10000")},
        )

    def test_custom_refuses_more_than_a_child_owes(self):
        kids = [child(1, "5000", name="Ada Obi")]
        with self.assertRaisesMessage(allocation.SplitError, "Ada Obi owes"):
            allocation.plan_split("10000", kids, "custom", {1: D("6000")})

    def test_custom_refuses_more_than_was_received(self):
        kids = [child(1, "50000"), child(2, "50000")]
        with self.assertRaisesMessage(allocation.SplitError, "more than"):
            allocation.plan_split("10000", kids, "custom", {1: D("6000"), 2: D("6000")})

    def test_custom_refuses_a_negative_share(self):
        with self.assertRaisesMessage(allocation.SplitError, "negative"):
            allocation.plan_split("10000", [child(1, "5000")], "custom", {1: D("-1")})

    def test_nobody_ticked_or_nothing_received(self):
        with self.assertRaisesMessage(allocation.SplitError, "Tick at least one"):
            allocation.plan_split("10000", [], "oldest")
        with self.assertRaisesMessage(allocation.SplitError, "amount received"):
            allocation.plan_split("0", [child(1, "5000")], "oldest")

    def test_an_unknown_mode_is_refused(self):
        with self.assertRaisesMessage(allocation.SplitError, "Choose how"):
            allocation.plan_split("10000", [child(1, "5000")], "lottery")
