"""Two copies of one payment arriving at the same moment, on a real database.

The duplicate check relies on a row lock, and SQLite has none, so this only runs on
Postgres. CI runs it there. Real threads with real connections are the only way to
show the lock is doing the work.
"""

from __future__ import annotations

import re
import threading
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from apps.academics.models import Class, Level
from apps.core.roles import Role
from apps.fees.models import Term, TermSequence
from apps.schools.models import Branch, School
from apps.students.models import Sex, Student

from .models import Payment


@skipUnlessDBFeature("has_select_for_update")
class SimultaneousDuplicateTests(TransactionTestCase):
    def test_simultaneous_copies_record_one_payment(self):
        school = School.all_objects.create(name="Alpha")
        branch = Branch.all_objects.create(school=school, name="North")
        klass = Class.all_objects.create(
            branch=branch, name="JSS 1", level=Level.JUNIOR_SECONDARY, year_in_level=1
        )
        Term.all_objects.create(
            branch=branch, name="First", academic_year="2026/2027",
            sequence=TermSequence.FIRST, is_current=True,
        )
        student = Student.all_objects.create(
            branch=branch, school_class=klass, admission_number="A1", first_name="Ada",
            last_name="Obi", sex=Sex.FEMALE, parent_name="P", parent_phone="08031234567",
        )
        bursar = get_user_model().objects.create_user(
            "bursar", password="pw", role=Role.BURSAR, school=school, branch=branch
        )
        # Fees, so the screen has a balance to take the payment against.
        from apps.fees.models import FeeComponent, FeeStructure

        structure = FeeStructure.all_objects.create(
            branch=branch, school_class=klass, term=Term.all_objects.get(branch=branch),
        )
        FeeComponent.all_objects.create(
            branch=branch, fee_structure=structure, name="Tuition", amount=Decimal("20000"),
        )

        # One confirm step, sent six times at once from the same signed-in page:
        # the double tap on a slow connection.
        first = Client()
        first.force_login(bursar)
        review = first.post(reverse("payments:record"), {
            "step": "review", "children": [student.pk], "amount": "5,000", "method": "cash",
            "reference": "", "date_paid": timezone.localdate().isoformat(),
            "label": "school_fees", "note": "", "share_mode": "proportional",
        })
        self.assertEqual(review.status_code, 200)
        token = re.search(r'name="token" value="([^"]+)"', review.content.decode()).group(1)
        data = {"step": "save", "token": token, "action": "confirm"}
        session = first.cookies[settings.SESSION_COOKIE_NAME].value

        copies = 6
        ready = threading.Barrier(copies)
        statuses = []

        def send():
            try:
                client = Client()
                client.cookies[settings.SESSION_COOKIE_NAME] = session
                ready.wait()
                statuses.append(client.post(reverse("payments:record"), data).status_code)
            finally:
                connection.close()

        threads = [threading.Thread(target=send) for _ in range(copies)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        # Exactly one payment. A copy that got there with the first waits on the row
        # lock and is sent to the same receipt (302); one that arrives after it saved
        # is turned away before saving, because the balance moved (409) or it now
        # looks like a duplicate (400). None may fail outright.
        self.assertEqual(len(statuses), copies)
        self.assertIn(302, statuses)
        self.assertTrue(set(statuses) <= {302, 400, 409}, statuses)
        self.assertEqual(Payment.all_objects.count(), 1)
        self.assertEqual(Payment.all_objects.get().amount, Decimal("5000"))
