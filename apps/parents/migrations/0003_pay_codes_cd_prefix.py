"""Pay codes now start "CD-" (CORD), not "SC-". Rewrites any already made."""

from django.db import migrations
from django.db.models import Value
from django.db.models.functions import Concat, Substr


def forwards(apps, schema_editor):
    PayCode = apps.get_model("parents", "PayCode")
    PayCode.objects.filter(code__startswith="SC-").update(
        code=Concat(Value("CD-"), Substr("code", 4))
    )


def backwards(apps, schema_editor):
    PayCode = apps.get_model("parents", "PayCode")
    PayCode.objects.filter(code__startswith="CD-").update(
        code=Concat(Value("SC-"), Substr("code", 4))
    )


class Migration(migrations.Migration):
    dependencies = [("parents", "0002_parentdevice")]
    operations = [migrations.RunPython(forwards, backwards)]
