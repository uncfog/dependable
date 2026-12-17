"""The quote page's link: a signed token, never an id or a figure.

The token carries only the application's random ``public_id``, signed with the
site's SECRET_KEY, so a link can't be guessed or edited into someone else's
quote. It holds no name, phone or price. It does not expire by itself: the page
says when the quote has expired and offers a fresh one.
"""

from __future__ import annotations

from django.core import signing

SALT = "founding.quote-link"


def make_token(application) -> str:
    return signing.dumps(str(application.public_id), salt=SALT, compress=False)


def read_token(token: str):
    """The application the token names, or None if it is forged or unknown."""
    from .models import PioneerApplication

    try:
        public_id = signing.loads(token, salt=SALT)
    except signing.BadSignature:
        return None
    return PioneerApplication.objects.filter(public_id=public_id).first()


def quote_path(application) -> str:
    from django.urls import reverse

    return reverse("founding:quote", args=[make_token(application)])
