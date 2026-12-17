"""Read forwarded bank credit alerts from a mailbox and match them.

    python manage.py founding_read_alerts

Run it on a schedule (a Railway cron service, every 5 or 10 minutes). It reads
unread messages over IMAP, stores each alert once, matches it, and marks the
message read. Set FOUNDING_IMAP_HOST, FOUNDING_IMAP_USER and
FOUNDING_IMAP_PASSWORD (for Gmail, an app password); FOUNDING_IMAP_FOLDER
defaults to INBOX.
"""

from __future__ import annotations

import imaplib

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.founding.alerts import body_of
from apps.founding.matching import record_alert


class Command(BaseCommand):
    help = "Read forwarded credit alerts from the alert mailbox and match them to founding applications."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50, help="Most messages to read in one run.")

    def handle(self, *args, limit, **options):
        host, user, password = settings.FOUNDING_IMAP_HOST, settings.FOUNDING_IMAP_USER, settings.FOUNDING_IMAP_PASSWORD
        if not (host and user and password):
            raise CommandError("Set FOUNDING_IMAP_HOST, FOUNDING_IMAP_USER and FOUNDING_IMAP_PASSWORD.")
        counts = {}
        with imaplib.IMAP4_SSL(host, timeout=30) as mailbox:
            mailbox.login(user, password)
            mailbox.select(settings.FOUNDING_IMAP_FOLDER)
            status, data = mailbox.search(None, "UNSEEN")
            if status != "OK":
                raise CommandError("The mailbox refused the search.")
            for number in data[0].split()[:limit]:
                status, parts = mailbox.fetch(number, "(RFC822)")
                if status != "OK" or not parts or not isinstance(parts[0], tuple):
                    continue
                text, sent = body_of(parts[0][1])
                alert, created = record_alert(text, fallback_time=sent)
                key = alert.status if created else "already read"
                counts[key] = counts.get(key, 0) + 1
                mailbox.store(number, "+FLAGS", "\\Seen")
        summary = ", ".join(f"{n} {k}" for k, n in sorted(counts.items())) or "no new alerts"
        self.stdout.write(summary)
