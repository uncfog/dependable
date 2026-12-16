"""Each person's summary of the day's payments. Run once a day, at about 6pm Lagos.

    python manage.py send_daily_summary
    python manage.py send_daily_summary --date 2026-12-16

"Today: 14 payments, ₦812,000 · 2 waiting to be checked", one per owner,
principal and bursar who has something to hear. Confirmed payments are told
here instead of one notice each. Safe to run twice: nobody is told twice.
"""

from __future__ import annotations

from datetime import date

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.notifications.reminders import Summary, daily_summary


class Command(BaseCommand):
    help = "Write each person's summary of today's payments."

    def add_arguments(self, parser):
        parser.add_argument("--date", help="Summarise this date (YYYY-MM-DD) instead of today.")

    def handle(self, *args, **options):
        today = timezone.localdate()
        if options["date"]:
            try:
                today = date.fromisoformat(options["date"])
            except ValueError as error:
                raise CommandError("--date must be YYYY-MM-DD.") from error
        summary = Summary()
        daily_summary(today, summary)
        for line in summary.lines:
            self.stdout.write(line)
        self.stdout.write(self.style.SUCCESS(f"Daily summary done: {summary.notified} written."))
