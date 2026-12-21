"""Tier 1 is ₦45,000 a term (the pricing spec). Only a price still at the old
₦30,000 moves; one already changed in the admin is left alone."""

from django.db import migrations

OLD, NEW = 30_000, 45_000


def raise_price(apps, schema_editor):
    apps.get_model("founding", "PricingTier").objects.filter(number=1, term_price=OLD).update(term_price=NEW)


def lower_price(apps, schema_editor):
    apps.get_model("founding", "PricingTier").objects.filter(number=1, term_price=NEW).update(term_price=OLD)


class Migration(migrations.Migration):
    dependencies = [("founding", "0012_pass_fields")]
    operations = [migrations.RunPython(raise_price, lower_price)]
