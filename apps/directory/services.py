"""Reading the directory, for the parent app's Find your school page."""

from __future__ import annotations

import re

from django.db.models import Count, Q
from django.utils.text import slugify

from .models import DirectorySchool


def normalise(value: str) -> str:
    """How two names are compared: case and spacing do not count."""
    return re.sub(r"\s+", " ", (value or "").strip()).casefold()


def dedupe_key(name: str, state: str) -> tuple[str, str]:
    return normalise(name), normalise(state)


def search(query: str, limit: int = 20) -> list[DirectorySchool]:
    """Directory schools not yet on CORD that match every word of ``query``.

    Nothing without a query: the directory is only there to answer a search.
    """
    query = (query or "").strip()
    if not query:
        return []
    rows = DirectorySchool.objects.filter(school__isnull=True)
    for word in query.split():
        rows = rows.filter(
            Q(name__icontains=word) | Q(town__icontains=word) | Q(state__icontains=word)
        )
    return list(rows.order_by("name")[:limit])


def unlinked_by_slug(slug: str) -> DirectorySchool | None:
    return DirectorySchool.objects.filter(slug=slug, school__isnull=True).first()


def interest_counts(limit: int = 50) -> list[DirectorySchool]:
    """Directory schools parents asked to join, most asked first, with ``asks``."""
    return list(
        DirectorySchool.objects.annotate(asks=Count("interests"))
        .filter(asks__gt=0)
        .select_related("school")
        .order_by("-asks", "name")[:limit]
    )


def unique_slug(name: str, place: str, taken: set[str]) -> str:
    base = slugify(f"{name} {place}")[:200] or "school"
    slug, n = base, 2
    while slug in taken or DirectorySchool.objects.filter(slug=slug).exists():
        slug = f"{base}-{n}"
        n += 1
    taken.add(slug)
    return slug
