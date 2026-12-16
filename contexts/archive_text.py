"""Local labels for generated archive files, independent of the viewer and source text."""

from pathlib import Path
import re

from .archive import _config, _identity, _read


_FIELDS = re.compile(r"\{([a-z_]+)\}")


class ArchiveText:
    def __init__(self, settings):
        labels = settings.get("labels", {})
        self.labels = labels if isinstance(labels, dict) else {}
        self.review_language = "Simplified Chinese" if settings.get("review_language") == "zh-CN" else "English"
        self.lang = "zh-CN" if settings.get("lang") == "zh-CN" else "en"

    def __call__(self, message, **fields):
        label = self.labels.get(message, message)
        if not isinstance(label, str) or not label.strip() or not label.isprintable():
            label = message
        if not fields:
            return label
        # Allow reordering, but never drop a reference or interpret format expressions.
        if sorted(_FIELDS.findall(label)) != sorted(fields):
            label = message
        return _FIELDS.sub(lambda match: str(fields[match[1]]), label)


ENGLISH = ArchiveText({})


def for_archive(root):
    """Use the same local profile for hooks, the follower, imports and the CLI."""
    try:
        archive_id = _identity(Path(root))
        if archive_id:
            settings = _read(_config().parent / "archives" / (archive_id + ".json"), limit=65536)
            if settings:
                return ArchiveText(settings)
    except (ValueError, OSError, RecursionError):
        # Optional display settings must never prevent event capture.
        pass
    return ENGLISH
