"""Ask the bank about every school whose "where parents pay" is not verified yet.

    python manage.py verify_bank_accounts            # dry run: reports, saves nothing
    python manage.py verify_bank_accounts --commit   # saves the ones the bank confirms

For the schools that saved their account before account checks were switched on.
Needs ``KORAPAY_SECRET_KEY``. A school the bank confirms is verified and its account
name set to the bank's; the owner and bursars are told (through the audit log, as
for the platform owner's Verify button). Not found and unavailable are reported and
left for the platform owner.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.schools import bank_lookup
from apps.schools.models import School


class Command(BaseCommand):
    help = "Verify unverified school bank accounts with Korapay. Dry run unless --commit."

    def add_arguments(self, parser):
        parser.add_argument("--commit", action="store_true", help="Save. Without it nothing is written.")

    def handle(self, *args, commit, **options):
        if not bank_lookup.is_configured():
            raise CommandError("KORAPAY_SECRET_KEY is not set, so no account can be checked.")
        schools = (
            School.all_objects.filter(bank_verified_at__isnull=True)
            .exclude(bank_account_number="").exclude(bank_name="")
            .order_by("name")
        )
        counts = {bank_lookup.FOUND: 0, bank_lookup.NOT_FOUND: 0, bank_lookup.UNAVAILABLE: 0}
        for school in schools:
            result = bank_lookup.resolve(school.bank_name, school.bank_account_number)
            counts[result.status] += 1
            tail = school.bank_account_number[-4:]
            if result.found:
                self.stdout.write(f"  found        {school.name} · {school.bank_name} …{tail} · {result.account_name}")
                if commit:
                    school.bank_account_name = result.account_name
                    school.bank_verified_at = timezone.now()
                    school.save(update_fields=["bank_account_name", "bank_verified_at", "updated_at"])
            else:
                self.stdout.write(f"  {result.status:<12} {school.name} · {school.bank_name} …{tail} · {result.message}")
        self.stdout.write(
            f"{counts[bank_lookup.FOUND]} confirmed, {counts[bank_lookup.NOT_FOUND]} not found, "
            f"{counts[bank_lookup.UNAVAILABLE]} could not be checked."
        )
        if not commit:
            self.stdout.write("Dry run: nothing saved. Run again with --commit to verify the confirmed ones.")
