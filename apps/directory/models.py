"""Schools that are not on SchoolCord yet, so a parent searching for one finds it.

Kept apart from :class:`apps.schools.models.School` on purpose: a directory row is
a name and a place copied from a public list, not a tenant. It has no bank
account, no pupils and no pay route, and :func:`apps.parents.services.school_by_slug`
never sees it. When the school joins, ``school`` is set and the row stops being
shown, because the school is then listed for real.

Nothing here names a person. A directory row keeps no contact details (the import
ignores any contact columns), and a parent's "Ask this school to join" is counted
as a bare row with a time: no parent, phone, name or address.
"""

from __future__ import annotations

from django.db import models
from django.db.models.functions import Lower


class DirectorySchool(models.Model):
    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=220, unique=True)
    town = models.CharField(max_length=120, blank=True)
    state = models.CharField(max_length=60, blank=True)
    #: Where the row came from ("State Ministry of Education list"), and when that
    #: list was published or read.
    source = models.CharField(max_length=200, blank=True)
    source_date = models.DateField(null=True, blank=True)
    #: Set by hand when the school joins SchoolCord. A linked row is no longer shown.
    school = models.ForeignKey(
        "schools.School", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="directory_entries",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"), Lower("state"), name="directory_school_unique_name_state"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.state})" if self.state else self.name

    @property
    def place(self) -> str:
        return ", ".join(part for part in (self.town, self.state) if part)


class DirectoryInterest(models.Model):
    """One "Ask this school to join". Anonymous on purpose: a school and a time."""

    school = models.ForeignKey(DirectorySchool, on_delete=models.CASCADE, related_name="interests")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "request to join"
        verbose_name_plural = "requests to join"

    def __str__(self) -> str:
        return str(self.school)
