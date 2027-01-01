"""Names and paths in one Unicode form, whatever system they come from."""

import unicodedata
from pathlib import Path, PurePath


def nfc(text: str) -> str:
    """Return text in the form in which names and paths are stored and compared."""
    return unicodedata.normalize("NFC", text)


def name_key(text: str) -> str:
    """Return a key that ignores case and Unicode form, for comparing names."""
    return nfc(nfc(text).casefold())


def on_disk(root: Path, path: PurePath | str) -> Path:
    """Return the file or folder that path, relative to root, stands for.

    path may be in another Unicode form than the name on the disk. Raises OSError if
    nothing has that name.
    """
    direct = root / path
    if direct.exists():
        return direct
    found = root
    for part in PurePath(path).parts:
        if not (found / part).exists():
            wanted = nfc(part)
            same = (p.name for p in found.iterdir() if nfc(p.name) == wanted)
            part = next(same, part)
        found /= part
    found.stat()
    return found
