"""Passes replace the slot fee.

A go-live that was paid with a slot fee (no pass picked) keeps what it paid:
the amount moves to ``amount_due`` before the column goes. A school still in
setup without a pass picks one, so nothing is copied for it. Applications keep
their ``slot_fee`` as the record of older quotes, for refunds.
"""

from django.db import migrations, models


def keep_what_was_paid(apps, schema_editor):
    GoLive = apps.get_model("founding", "GoLive")
    GoLive.objects.filter(amount_due__isnull=True, slot_fee__isnull=False).exclude(status="setup").update(
        amount_due=models.F("slot_fee"),
    )


#: The slot fees before passes, by tier, put back if this migration is undone.
_OLD_SLOT_FEES = {1: 10_000, 2: 20_000, 3: 40_000, 4: 75_000, 5: 150_000}


def put_slot_fees_back(apps, schema_editor):
    PricingTier = apps.get_model("founding", "PricingTier")
    for tier in PricingTier.objects.filter(slot_fee__isnull=True):
        tier.slot_fee = _OLD_SLOT_FEES.get(tier.number, 0)
        tier.save(update_fields=["slot_fee"])


class Migration(migrations.Migration):

    dependencies = [
        ("founding", "0014_founding_price_and_term_ends"),
    ]

    operations = [
        migrations.RunPython(keep_what_was_paid, migrations.RunPython.noop),
        # Nullable first, so going back re-adds the column without a default.
        migrations.AlterField(
            model_name="pricingtier",
            name="slot_fee",
            field=models.PositiveIntegerField(blank=True, null=True, verbose_name="slot fee (₦)"),
        ),
        migrations.RunPython(migrations.RunPython.noop, put_slot_fees_back),
        migrations.RemoveField(
            model_name="golive",
            name="slot_fee",
        ),
        migrations.RemoveField(
            model_name="pricingtier",
            name="slot_fee",
        ),
        migrations.AlterField(
            model_name="pioneerapplication",
            name="slot_fee",
            field=models.PositiveIntegerField(
                blank=True, null=True, verbose_name="slot fee paid, older quotes (₦)"
            ),
        ),
    ]
