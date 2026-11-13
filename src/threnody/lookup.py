"""Looking up albums in the inventory by words from their folder, title or credits."""

import sqlite3
import unicodedata


def fold(text: str) -> str:
    """Reduce text to lower-case letters and digits without accents.

    "AC/DC" and "AC-DC" both fold to "acdc", "a‐ha" (with U+2010) to "aha". A name
    listed in NFD, as a share mounted on macOS lists it, folds like its NFC form.
    """
    return "".join(
        c for c in unicodedata.normalize("NFKD", text).casefold() if c.isalnum()
    )


def find(con: sqlite3.Connection, words: list[str]) -> list[str]:
    """Return the folders of the albums whose folder name, title, folder artist or
    credited names contain every word, compared folded."""
    keys = [k for k in map(fold, words) if k]
    names: dict[int, list[str]] = {}
    for album_id, artist in con.execute(
        "SELECT DISTINCT album_id, artist FROM album_credit"
    ):
        names.setdefault(album_id, []).append(artist)
    rows = con.execute(
        "SELECT al.id, al.folder, al.title, fa.name FROM album al "
        "JOIN artist fa ON fa.id = al.folder_artist_id ORDER BY al.folder"
    )
    hits = []
    for album_id, folder, title, folder_artist in rows:
        # Each field is folded on its own and the results joined by a space, which
        # no key contains, so a key cannot match across two fields.
        fields = (folder, title, folder_artist, *names.get(album_id, []))
        text = " ".join(map(fold, fields))
        if all(k in text for k in keys):
            hits.append(folder)
    return hits
