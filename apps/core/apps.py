from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.core"
    label = "core"
    verbose_name = "Core"

    def ready(self):
        # Importing the module is what registers the checks -- they are declared
        # with @register decorators. Here rather than at module scope because a
        # check may read settings and touch the app registry, neither of which is
        # ready while apps.py itself is being imported.
        from . import checks  # noqa: F401

        _teach_mime_types()


#: What the app accepts as uploads. A slim container has no system mime table and
#: Python's own does not know these, so a file would go to the bucket as
#: application/octet-stream, which the bucket refuses.
MIME_TYPES = {
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
    ".csv": "text/csv",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
    ".heic": "image/heic",
    ".heif": "image/heif",
    ".webp": "image/webp",
}


def _teach_mime_types() -> None:
    import mimetypes

    for extension, content_type in MIME_TYPES.items():
        mimetypes.add_type(content_type, extension)
