"""Point your Telegram bot's buttons at this site.

    python manage.py founding_telegram_webhook

Run once after deploying (and again if PUBLIC_BASE_URL or
TELEGRAM_WEBHOOK_SECRET changes). Needs TELEGRAM_BOT_TOKEN,
TELEGRAM_WEBHOOK_SECRET and PUBLIC_BASE_URL.
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.urls import reverse

from apps.founding.notify import telegram_call


class Command(BaseCommand):
    help = "Register the Telegram webhook that receives Confirm and Reject taps."

    def handle(self, *args, **options):
        base = settings.PUBLIC_BASE_URL
        if not (settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_WEBHOOK_SECRET and base):
            raise CommandError("Set TELEGRAM_BOT_TOKEN, TELEGRAM_WEBHOOK_SECRET and PUBLIC_BASE_URL first.")
        url = base + reverse("founding:telegram")
        result = telegram_call("setWebhook", {
            "url": url,
            "secret_token": settings.TELEGRAM_WEBHOOK_SECRET,
            "allowed_updates": ["callback_query"],
        })
        if not (result and result.get("ok")):
            raise CommandError(f"Telegram refused the webhook: {result}")
        self.stdout.write(f"Telegram buttons now reach {url}")
