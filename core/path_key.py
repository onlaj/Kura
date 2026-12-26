"""Compare stored paths with paths read from disk."""
import os
import sys
import unicodedata


def path_key(path: str) -> str:
    """Key under which two spellings of the same absolute path are equal."""
    key = os.path.normcase(path)
    if sys.platform == "darwin":
        # File dialogs and directory listings may compose accents differently
        key = unicodedata.normalize("NFC", key)
    return key


def is_inside(path: str, folder: str) -> bool:
    """Whether path lies somewhere below folder (both absolute)."""
    return path_key(path).startswith(path_key(folder).rstrip(os.sep) + os.sep)
